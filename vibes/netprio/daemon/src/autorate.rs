//! Finds the speed of the line. Pings that get slower under load mean that a queue builds up at the router or provider;
//! the limit then goes just below what the line delivered, and slowly up again afterwards.

use std::collections::VecDeque;

const MBIT: f64 = 1e6;
const FLOOR: [f64; 2] = [3.0 * MBIT, 1.0 * MBIT];
const BUSY: [f64; 2] = [3.0 * MBIT, 1.0 * MBIT];
const DELAY: f64 = 0.015;
const PAUSE: f64 = 1.2;
/// So many cuts without a single fast ping, and the delay has another reason than our own traffic.
const USELESS: u32 = 10;

pub const TARGETS: [[u8; 4]; 3] = [[1, 1, 1, 1], [9, 9, 9, 9], [1, 0, 0, 1]];

pub struct Direction {
    floor: f64,
    /// What the network card can do.
    widest: f64,
    ceiling: f64,
    pub rate: f64,
    pub knee: Option<f64>,
    best: f64,
    recent: VecDeque<f64>,
    probe: Option<f64>,
    grown: u32,
    /// When the current series of cuts began, the last one, and the values before it.
    cuts: Option<Cuts>,
}

struct Cuts {
    first: f64,
    last: f64,
    rate: f64,
    knee: Option<f64>,
    best: f64,
}

impl Direction {
    fn new(floor: f64, learned: Option<f64>, ceiling: f64) -> Self {
        let rate = learned.unwrap_or(ceiling).clamp(floor, ceiling);
        let knee = learned.map(|_| rate);
        Self {
            floor,
            widest: ceiling,
            ceiling,
            rate,
            knee,
            best: knee.unwrap_or(0.0),
            recent: VecDeque::new(),
            probe: None,
            grown: 0,
            cuts: None,
        }
    }

    fn observe(&mut self, throughput: f64) {
        if self.recent.len() == 8 {
            self.recent.pop_front();
        }
        self.recent.push_back(throughput);
    }

    fn throughput(&self) -> f64 {
        if self.recent.is_empty() { 0.0 } else { self.recent.iter().sum::<f64>() / self.recent.len() as f64 }
    }

    pub fn limit(&self) -> f64 {
        self.probe.unwrap_or(self.rate)
    }

    /// The speed of the line, even while the limit is far lower because somebody else uses it.
    pub fn speed(&self) -> Option<f64> {
        self.knee.map(|_| self.best.max(self.rate).min(self.ceiling))
    }

    fn set_ceiling(&mut self, ceiling: Option<f64>) {
        let ceiling = ceiling.unwrap_or(self.widest).clamp(self.floor, self.widest.max(self.floor));
        if ceiling != self.ceiling {
            self.ceiling = ceiling;
            self.rate = if self.knee.is_none() { ceiling } else { self.rate.min(ceiling) };
        }
    }

    fn reached(&self) -> f64 {
        let mut sorted: Vec<f64> = self.recent.iter().copied().collect();
        sorted.sort_by(|a, b| b.total_cmp(a));
        sorted.get(1).or(sorted.first()).copied().unwrap_or(0.0).min(self.rate)
    }

    /// It turned out that somebody else had filled the line.
    fn undo_cuts(&mut self, now: f64) {
        if let Some(cuts) = self.cuts.take_if(|cuts| now - cuts.first < 30.0) {
            (self.rate, self.knee, self.best) = (cuts.rate.min(self.ceiling), cuts.knee, cuts.best);
        }
    }

    fn cut(&mut self, now: f64) {
        match &mut self.cuts {
            Some(cuts) if now - cuts.last < 10.0 => cuts.last = now,
            cuts => *cuts = Some(Cuts { first: now, last: now, rate: self.rate, knee: self.knee, best: self.best }),
        }
        let reached = self.reached();
        let knee = self.rate.min(reached * 1.02);
        self.grown = 0;
        self.knee = Some(knee);
        self.best = (self.best * 0.98).max(knee);
        self.rate = self.floor.max(0.25 * self.best).max(reached * 0.92);
    }

    fn grow(&mut self) {
        if self.throughput() < 0.75 * self.rate {
            return;
        }
        self.grown += 1;
        let step = match self.knee {
            Some(knee) if self.rate < 1.06 * knee && self.grown < 100 => {
                if self.rate > 0.95 * knee {
                    1.0008
                } else {
                    1.004
                }
            }
            _ => 1.015,
        };
        self.rate = self.ceiling.min(self.rate * step);
    }
}

pub struct Autorate {
    pub directions: [Direction; 2],
    base: [Option<f64>; TARGETS.len()],
    delays: VecDeque<f64>,
    cut_at: f64,
    pub delay: Option<f64>,
    idle_pings: u32,
    useless_cuts: u32,
}

impl Autorate {
    pub fn new(learned: [Option<f64>; 2], ceiling: f64) -> Self {
        Self {
            directions: [0, 1].map(|way| Direction::new(FLOOR[way], learned[way], ceiling)),
            base: [None; TARGETS.len()],
            delays: VecDeque::new(),
            cut_at: 0.0,
            delay: None,
            idle_pings: 0,
            useless_cuts: 0,
        }
    }

    /// The line cannot be faster than this, as far as anybody knows.
    pub fn set_ceilings(&mut self, ceilings: [Option<f64>; 2]) {
        self.directions.iter_mut().zip(ceilings).for_each(|(way, ceiling)| way.set_ceiling(ceiling));
    }

    pub fn busy(&self) -> bool {
        // At the lowest limit nothing can get faster than that, but it still has to count as load to grow again.
        self.directions.iter().zip(BUSY).any(|(way, busy)| way.throughput() > busy.min(0.75 * way.rate))
    }

    fn add_delay(&mut self, delay: f64) {
        if self.delays.len() == 3 {
            self.delays.pop_front();
        }
        self.delays.push_back(delay);
    }

    pub fn lost(&mut self, target: usize) {
        if self.base[target].is_some() {
            self.add_delay(f64::INFINITY);
        }
    }

    pub fn answered(&mut self, target: usize, time: f64) {
        let busy = self.busy();
        self.idle_pings += !busy as u32;
        let base = match self.base[target] {
            Some(base) if time >= base => base + (time - base) * if busy { 0.001 } else { 0.1 },
            _ => time,
        };
        self.base[target] = Some(base);
        self.delay = Some(time - base);
        if time - base <= DELAY {
            self.useless_cuts = 0;
        }
        self.add_delay(time - base);
    }

    /// The directions whose queue is probably the full one.
    fn full(&self) -> [bool; 2] {
        // A download alone causes a few percent of upload for its ACKs, and the other way round.
        [0, 1].map(|index| {
            let (way, other) = (&self.directions[index], &self.directions[1 - index]);
            let share = |way: &Direction| way.throughput() / way.knee.unwrap_or(way.ceiling);
            way.throughput() > (0.06 * other.throughput()).max(way.floor / 2.0)
                && (way.knee.is_none() || other.knee.is_none() || share(way) > 0.6 * share(other))
        })
    }

    /// Has to be called every 250 ms. A direction that yields to other devices is slow for their sake, so a delay there
    /// says nothing about the limit.
    pub fn update(&mut self, throughput: [f64; 2], yielding: [bool; 2], now: f64) {
        for (way, throughput) in self.directions.iter_mut().zip(throughput) {
            way.observe(throughput);
        }
        if !self.busy() {
            self.delays.clear();
            self.directions.iter_mut().for_each(|way| way.probe = None);
            return;
        }
        let mut full = self.full();
        if yielding.contains(&true) {
            full = [0, 1].map(|way| full[way] && !yielding[way]);
            for way in (0..2).filter(|way| yielding[*way]) {
                self.directions[way].undo_cuts(now);
            }
            if full == [false; 2] {
                self.delays.clear();
                self.directions.iter_mut().for_each(|way| way.probe = None);
                return;
            }
        }
        let full_ways = |ways: &'_ mut [Direction; 2], change: &dyn Fn(&mut Direction)| {
            ways.iter_mut().zip(full).filter(|(_, full)| *full).for_each(|(way, _)| change(way));
        };
        if self.idle_pings < 3 && self.base.iter().flatten().count() >= 2 {
            // Started in the middle of a download: empty the queue once to see how fast pings are without it.
            self.idle_pings = 3;
            self.cut_at = now + PAUSE;
            full_ways(&mut self.directions, &|way| way.probe = Some(way.floor.max(0.5 * way.reached())));
            return;
        }
        if now < self.cut_at {
            return;
        }
        self.directions.iter_mut().for_each(|way| way.probe = None);
        if self.delays.iter().filter(|delay| **delay > DELAY).count() >= 2 {
            if now - self.cut_at >= PAUSE {
                self.cut_at = now;
                self.delays.clear();
                full_ways(&mut self.directions, &|way| way.cut(now));
                self.useless_cuts += 1;
                if self.useless_cuts == USELESS {
                    // The route has changed, somebody else fills the line, or nobody answers any more: measure anew.
                    self.useless_cuts = 0;
                    self.idle_pings = 0;
                    self.base = Default::default();
                }
            }
        } else if now - self.cut_at > PAUSE && self.delays.back().is_none_or(|delay| *delay <= DELAY) {
            self.directions.iter_mut().for_each(Direction::grow);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Runs against a line with a queue of 200 ms. Returns the limits and the average ping of the last minute.
    fn simulate(line: fn(f64) -> [f64; 2], wanted: fn(f64) -> [f64; 2]) -> ([f64; 2], f64) {
        let mut autorate = Autorate::new([None, None], 1000.0 * MBIT);
        let mut queue = [0.0f64; 2];
        let mut pings = Vec::new();
        let mut random = 1u64;
        for step in 0..960 {
            let now = step as f64 / 4.0;
            let (line, wanted) = (line(now), wanted(now));
            let mut noise = || {
                random = random.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                (random >> 33) as f64 / (1u64 << 31) as f64
            };
            let mut throughput = [0.0; 2];
            for way in 0..2 {
                let sent = wanted[way].min(autorate.directions[way].limit());
                queue[way] = (queue[way] + (sent - line[way]) / 4.0).clamp(0.0, line[way] * 0.2);
                throughput[way] = sent.min(line[way]) * (0.95 + 0.1 * noise());
            }
            let ping = 0.012 + queue[0] / line[0] + queue[1] / line[1] + 0.002 * noise();
            pings.push(ping);
            autorate.answered(step % TARGETS.len(), ping);
            autorate.update(throughput, [false; 2], now);
        }
        let last = &pings[pings.len() - 240..];
        (autorate.directions.map(|way| way.rate), last.iter().sum::<f64>() / last.len() as f64)
    }

    fn download(now: f64) -> [f64; 2] {
        if now < 5.0 { [0.0; 2] } else { [1000.0 * MBIT, 2.0 * MBIT] }
    }

    #[test]
    fn finds_the_line_speed() {
        for (line, speed) in [
            ((|_| [50.0 * MBIT, 10.0 * MBIT]) as fn(f64) -> [f64; 2], 50.0),
            (|_| [250.0 * MBIT, 40.0 * MBIT], 250.0),
            (|_| [900.0 * MBIT, 100.0 * MBIT], 900.0),
        ] {
            let (rates, ping) = simulate(line, download);
            assert!((0.85 * speed..1.08 * speed).contains(&(rates[0] / MBIT)), "{speed}: {}", rates[0] / MBIT);
            assert!(rates[1] > 500.0 * MBIT, "the upload was never full");
            assert!(ping < 0.030, "{speed}: {ping}");
        }
    }

    #[test]
    fn follows_a_line_that_gets_slower_and_faster() {
        let line =
            |now| if (40.0..100.0).contains(&now) { [100.0 * MBIT, 40.0 * MBIT] } else { [250.0 * MBIT, 40.0 * MBIT] };
        let (rates, ping) = simulate(line, download);
        assert!((210.0..270.0).contains(&(rates[0] / MBIT)), "{}", rates[0] / MBIT);
        assert!(ping < 0.030, "{ping}");
    }

    #[test]
    fn copes_with_a_download_that_was_already_running() {
        let (rates, ping) = simulate(|_| [100.0 * MBIT, 20.0 * MBIT], |_| [1000.0 * MBIT, 3.0 * MBIT]);
        assert!((85.0..108.0).contains(&(rates[0] / MBIT)), "{}", rates[0] / MBIT);
        assert!(ping < 0.030, "{ping}");
    }

    #[test]
    fn lost_pings_without_load_change_nothing() {
        let mut autorate = Autorate::new([Some(80.0 * MBIT), None], 1000.0 * MBIT);
        autorate.answered(0, 0.01);
        for step in 0..100 {
            autorate.lost(0);
            autorate.update([0.0; 2], [false; 2], step as f64 / 4.0);
        }
        assert_eq!(autorate.directions[0].rate, 80.0 * MBIT);
    }

    #[test]
    fn starts_at_the_speed_of_the_modem_and_never_exceeds_it() {
        let mut autorate = Autorate::new([Some(80.0 * MBIT), None], 1000.0 * MBIT);
        autorate.set_ceilings([Some(50.0 * MBIT), Some(20.0 * MBIT)]);
        assert_eq!(autorate.directions.each_ref().map(|way| way.limit()), [50.0 * MBIT, 20.0 * MBIT]);
        for step in 0..400 {
            autorate.answered(step % TARGETS.len(), 0.01);
            autorate.update([50.0 * MBIT, 20.0 * MBIT], [false; 2], step as f64 / 4.0);
            assert!(autorate.directions[0].limit() <= 50.0 * MBIT && autorate.directions[1].limit() <= 20.0 * MBIT);
        }
        autorate.set_ceilings([None; 2]);
        assert_eq!(autorate.directions[1].limit(), 1000.0 * MBIT);
    }

    #[test]
    fn delays_while_yielding_change_nothing() {
        let mut autorate = Autorate::new([Some(80.0 * MBIT), Some(20.0 * MBIT)], 1000.0 * MBIT);
        for step in 0..400 {
            autorate.answered(step % TARGETS.len(), if step < 10 { 0.01 } else { 0.2 });
            autorate.update([20.0 * MBIT, 0.4 * MBIT], [step >= 40, false], step as f64 / 4.0);
            assert!(step != 39 || autorate.directions[0].limit() < 25.0 * MBIT);
        }
        assert_eq!(autorate.directions[0].speed(), Some(80.0 * MBIT));
        assert_eq!(autorate.directions[0].limit(), 80.0 * MBIT);
    }
}
