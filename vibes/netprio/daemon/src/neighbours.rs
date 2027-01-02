//! Works out how much the other devices behind the router use: what went through the line minus our own traffic. From
//! that follows how much the programs that yield to them may take.

use std::collections::VecDeque;

/// The numbers of the router are this old when it publishes them, in seconds.
const LAGS: [f64; 4] = [0.25, 0.5, 0.75, 1.0];
const REMEMBERED: usize = 4;
const LOWEST: f64 = 0.05;
/// A FRITZ!Box renews its numbers every three seconds.
const RENEWAL: f64 = 2.5;

pub struct Neighbours {
    /// The router also counts headers we do not see, above all those of a VPN.
    overhead: f64,
    /// Our own traffic up to several points in time.
    own: VecDeque<(f64, [u64; 2])>,
    seen: Option<[u64; 2]>,
    /// When the numbers of the router changed last.
    renewed: Option<f64>,
    used: VecDeque<[f64; 2]>,
}

impl Neighbours {
    pub fn new(tunnel: bool) -> Self {
        let overhead = if tunnel { 1.07 } else { 1.02 };
        Self { overhead, own: VecDeque::new(), seen: None, renewed: None, used: VecDeque::new() }
    }

    pub fn note(&mut self, now: f64, own: [u64; 2]) {
        self.own.push_back((now, own));
        while self.own.front().is_some_and(|(time, _)| now - time > 15.0) {
            self.own.pop_front();
        }
    }

    pub fn forget(&mut self) {
        (self.seen, self.renewed) = (None, None);
        self.used.clear();
    }

    pub fn due(&self, now: f64) -> bool {
        self.renewed.is_none_or(|time| now - time >= RENEWAL)
    }

    pub fn outdated(&self, now: f64) -> bool {
        self.renewed.is_some_and(|time| now - time > 12.0)
    }

    fn own_until(&self, time: f64, way: usize) -> f64 {
        let next = self.own.partition_point(|(noted, _)| *noted < time).clamp(1, self.own.len() - 1);
        let ((before, low), (after, high)) = (self.own[next - 1], self.own[next]);
        let share = ((time - before) / (after - before)).clamp(0.0, 1.0);
        low[way] as f64 + (high[way] - low[way]) as f64 * share
    }

    /// The router has counted this many bytes, download and upload.
    pub fn counted(&mut self, now: f64, counted: [u64; 2]) {
        let before = self.seen.replace(counted);
        let Some(before) = before.filter(|before| *before != counted) else { return };
        let Some(since) = self.renewed.replace(now) else { return };
        let span = now - since;
        if self.own.len() < 2 || !(1.5..12.0).contains(&span) || (0..2).any(|way| counted[way] < before[way]) {
            return;
        }
        let used = [0, 1].map(|way| {
            let own = LAGS.map(|lag| self.own_until(now - lag, way) - self.own_until(since - lag, way));
            let own = own.into_iter().fold(0.0, f64::max) * self.overhead;
            ((counted[way] - before[way]) as f64 - own).max(0.0) * 8.0 / span
        });
        if self.used.len() == REMEMBERED {
            self.used.pop_front();
        }
        self.used.push_back(used);
    }

    /// What the other devices used lately, in bits per second.
    pub fn rate(&self) -> Option<[u64; 2]> {
        self.used.back().map(|used| used.map(|rate| rate as u64))
    }

    /// What is left for the yielding programs. Some of the line stays free, since the others could not get faster
    /// otherwise, and nobody would notice that they want to.
    pub fn leftover(&self, line: [f64; 2]) -> Option<[f64; 2]> {
        (!self.used.is_empty()).then(|| {
            [0, 1].map(|way| {
                // Videos load in bursts, so a short break does not mean that they are done.
                let used = self.used.iter().map(|used| used[way]).fold(0.0, f64::max);
                let spare = used.min(0.15 * line[way]).max(used / 2.0);
                (line[way] - used - spare).max(LOWEST * line[way])
            })
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const LINE: f64 = 55e6;

    /// The average speeds of a greedy yielding program and another device in each second. The device wants what
    /// `wanted` says, but only gets faster while the line has room. Even a full line leaves a few Mbit/s to it.
    fn simulate(wanted: fn(f64) -> f64) -> Vec<[f64; 2]> {
        let mut neighbours = Neighbours::new(false);
        let (mut own, mut whole, mut published) = (0.0, 0.0, 0.0);
        let mut other: f64 = 0.0;
        let mut speeds = Vec::new();
        for step in 0..4 * 240 {
            let now = step as f64 / 4.0;
            let steam = neighbours.leftover([LINE; 2]).map_or(LINE, |leftover| leftover[0]);
            let share = (LINE / (steam + other)).min(1.0);
            let got = [steam * share, other * share];
            own += got[0] / 32.0;
            whole += (got[0] + got[1]) / 32.0;
            other = if share < 1.0 { got[1] } else { other * 1.08 }.max(3e6).min(wanted(now));
            neighbours.note(now, [own as u64, 0]);
            if step % 12 == 3 {
                published = whole;
            }
            if step % 12 == 5 {
                neighbours.counted(now, [published as u64, 0]);
            }
            speeds.push(got);
        }
        let mean = |part: &[[f64; 2]]| [0, 1].map(|who| part.iter().map(|got| got[who]).sum::<f64>() / 4e6);
        speeds.chunks(4).map(mean).collect()
    }

    #[test]
    fn makes_room_for_another_device_and_takes_it_back() {
        let speeds = simulate(|now| if (60.0..150.0).contains(&now) { 50e6 } else { 0.0 });
        assert!(speeds[50][0] > 50.0, "{:?}", speeds[50]);
        assert!(speeds[100][1] > 35.0, "{:?}", speeds[100]);
        assert!(speeds[145][1] > 40.0 && speeds[145][0] < 8.0, "{:?}", speeds[145]);
        assert!(speeds[180][0] > 50.0, "{:?}", speeds[180]);
    }

    #[test]
    fn a_small_stream_takes_little() {
        let speeds = simulate(|_| 4e6);
        assert!(speeds[200][0] > 44.0 && speeds[200][1] > 3.9, "{:?}", speeds[200]);
    }

    #[test]
    fn starts_anew_after_a_reconnect() {
        let mut neighbours = Neighbours::new(false);
        for (now, counted) in [(0.0, 100), (3.0, 5_000_000), (6.0, 10), (9.0, 20)] {
            neighbours.note(now, [0; 2]);
            neighbours.counted(now, [counted, 0]);
        }
        assert_eq!(neighbours.used, [[80.0 / 3.0, 0.0]]);
        assert_eq!(neighbours.rate(), Some([26, 0]));
        neighbours.forget();
        assert_eq!(neighbours.rate(), None);
    }
}
