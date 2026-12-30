//! Settings, rules, learned speeds and usage in /var/lib/netprio.

use std::collections::{BTreeMap, HashMap};
use std::fs::{self, File};
use std::io::{ErrorKind, Write};
use std::path::{Path, PathBuf};

use serde::{Deserialize, Serialize};

use crate::Result;
use crate::shaper::Priority;

#[derive(Clone, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct Settings {
    pub enabled: bool,
    pub focus: bool,
    pub auto: bool,
    pub down: u64,
    pub up: u64,
}

impl Default for Settings {
    fn default() -> Self {
        Self { enabled: true, focus: true, auto: true, down: 100_000_000, up: 20_000_000 }
    }
}

#[derive(Clone, Default, PartialEq, Debug, Serialize, Deserialize)]
#[serde(default)]
pub struct Rule {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    pub priority: Priority,
    pub down: Option<u64>,
    pub up: Option<u64>,
    pub blocked: bool,
    /// To the other devices at the same line, while the priority is low. On unless switched off.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub yields: Option<bool>,
}

impl Rule {
    pub fn is_default(&self) -> bool {
        *self == Self { name: self.name.clone(), ..Self::default() }
    }
}

/// Download and upload.
pub type Learned = [Option<f64>; 2];

#[derive(Serialize, Deserialize)]
#[serde(default)]
struct State {
    settings: Settings,
    rules: BTreeMap<String, Rule>,
    learned: BTreeMap<String, Learned>,
}

impl Default for State {
    fn default() -> Self {
        let preset = [
            ("steam", "Steam", Priority::Low),
            ("obs", "OBS", Priority::Critical),
            ("discord", "Discord", Priority::High),
        ];
        let rules = preset.map(|(key, name, priority)| {
            (key.to_owned(), Rule { name: Some(name.to_owned()), priority, ..Rule::default() })
        });
        Self { settings: Settings::default(), rules: rules.into(), learned: BTreeMap::new() }
    }
}

#[derive(Clone, Default, Serialize, Deserialize)]
pub struct Usage {
    pub name: String,
    pub down: u64,
    pub up: u64,
}

type Day = HashMap<String, Usage>;

pub struct Store {
    folder: PathBuf,
    pub settings: Settings,
    pub rules: BTreeMap<String, Rule>,
    pub learned: BTreeMap<String, Learned>,
    saved: String,
    today: String,
    usage: Day,
}

/// A damaged file is kept under another name. One that cannot be read is an error, so that nothing overwrites it.
fn load<T: Default + for<'a> Deserialize<'a>>(path: &Path) -> Result<T> {
    let text = match fs::read(path) {
        Err(problem) if problem.kind() == ErrorKind::NotFound => return Ok(T::default()),
        text => text.map_err(|problem| format!("{}: {problem}", path.display()))?,
    };
    Ok(serde_json::from_slice(&text).unwrap_or_else(|problem| {
        warn!("{} is damaged, starting anew: {problem}", path.display());
        let _ = fs::rename(path, path.with_extension("damaged"));
        T::default()
    }))
}

fn replace(path: &Path, content: &str, sync: bool) -> Result<()> {
    let fresh = path.with_extension("new");
    let mut file = File::create(&fresh)?;
    file.write_all(content.as_bytes())?;
    if sync {
        file.sync_all()?;
    }
    Ok(fs::rename(fresh, path)?)
}

/// The date `ago` days before today.
fn date(ago: i32) -> (String, i32, i32) {
    unsafe {
        let now = libc::time(std::ptr::null_mut());
        let mut day: libc::tm = std::mem::zeroed();
        libc::localtime_r(&now, &mut day);
        // Noon, so that the changes to and from daylight saving time do not matter.
        (day.tm_hour, day.tm_min, day.tm_sec) = (12, 0, 0);
        day.tm_isdst = -1;
        day.tm_mday -= ago;
        libc::mktime(&mut day);
        let text = format!("{:04}-{:02}-{:02}", day.tm_year + 1900, day.tm_mon + 1, day.tm_mday);
        (text, (day.tm_wday + 6) % 7, day.tm_mday - 1)
    }
}

impl Store {
    pub fn new(folder: &Path) -> Result<Self> {
        fs::create_dir_all(folder.join("usage"))?;
        let State { settings, rules, learned } = load(&folder.join("state.json"))?;
        let today = date(0).0;
        let usage = load(&folder.join(format!("usage/{today}.json")))?;
        Ok(Self { folder: folder.to_owned(), settings, rules, learned, saved: String::new(), today, usage })
    }

    pub fn rule(&self, key: &str) -> Rule {
        self.rules.get(key).cloned().unwrap_or_default()
    }

    pub fn save(&mut self) -> Result<()> {
        let state = State { settings: self.settings.clone(), rules: self.rules.clone(), learned: self.learned.clone() };
        let text = serde_json::to_string_pretty(&state)?;
        if text != self.saved {
            replace(&self.folder.join("state.json"), &text, true)?;
            self.saved = text;
        }
        Ok(())
    }

    /// Adds what was used since the last call: key, name, bytes received and sent.
    pub fn add_usage(&mut self, used: impl Iterator<Item = (String, String, [u64; 2])>) -> Result<()> {
        let today = date(0).0;
        if today != self.today {
            self.usage = load(&self.folder.join(format!("usage/{today}.json")))?;
            self.today = today;
        }
        let mut changed = false;
        for (key, name, [down, up]) in used {
            let entry = self.usage.entry(key).or_default();
            entry.name = name;
            entry.down += down;
            entry.up += up;
            changed = true;
        }
        if changed {
            let text = serde_json::to_string(&self.usage)?;
            replace(&self.folder.join(format!("usage/{}.json", self.today)), &text, false)?;
        }
        Ok(())
    }

    /// The programs used today or since the start of the week or month, the busiest first.
    pub fn read_usage(&self, period: &str) -> Result<Vec<(String, Usage)>> {
        let (_, weekday, day) = date(0);
        let days = match period {
            "today" => 0,
            "week" => weekday,
            "month" => day,
            _ => return Err(format!("unknown period {period}").into()),
        };
        let mut sum = self.usage.clone();
        for ago in 0..=days {
            let name = date(ago).0;
            if name == self.today {
                continue;
            }
            for (key, used) in load::<Day>(&self.folder.join(format!("usage/{name}.json")))? {
                let entry = sum.entry(key).or_default();
                entry.down += used.down;
                entry.up += used.up;
                if entry.name.is_empty() {
                    entry.name = used.name;
                }
            }
        }
        let mut sorted: Vec<_> = sum.into_iter().collect();
        sorted.sort_by_key(|(_, used)| std::cmp::Reverse(used.down + used.up));
        Ok(sorted)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn folder(name: &str) -> PathBuf {
        let folder = std::env::temp_dir().join(format!("netprio-test-{}-{name}", std::process::id()));
        let _ = fs::remove_dir_all(&folder);
        folder
    }

    #[test]
    fn keeps_settings_and_usage() {
        let folder = folder("store");
        let mut store = Store::new(&folder).unwrap();
        assert_eq!(store.rule("steam").priority, Priority::Low);
        store.settings.focus = false;
        store.rules.remove("obs");
        store.learned.insert("eth0".into(), [Some(5e7), None]);
        store.save().unwrap();
        let used = |amount| [("browser".to_owned(), "Browser".to_owned(), [amount, 1])].into_iter();
        store.add_usage(used(100)).unwrap();
        store.add_usage(used(50)).unwrap();

        let store = Store::new(&folder).unwrap();
        assert!(!store.settings.focus);
        assert_eq!(store.rule("obs"), Rule::default());
        assert_eq!(store.learned["eth0"], [Some(5e7), None]);
        for period in ["today", "week", "month"] {
            let usage = store.read_usage(period).unwrap();
            assert_eq!((usage[0].0.as_str(), usage[0].1.down, usage[0].1.up), ("browser", 150, 2));
        }
        assert!(store.read_usage("year").is_err());
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn survives_a_damaged_file() {
        let folder = folder("damaged");
        fs::create_dir_all(&folder).unwrap();
        fs::write(folder.join("state.json"), "{\"settings\": ").unwrap();
        let store = Store::new(&folder).unwrap();
        assert!(store.settings.enabled);
        assert!(folder.join("state.damaged").exists());
        fs::create_dir(folder.join("state.json")).unwrap();
        assert!(Store::new(&folder).is_err());
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn counts_days() {
        let (_, weekday, day) = date(0);
        assert_eq!(date(weekday).1, 0);
        assert_eq!(date(day).2, 0);
    }
}
