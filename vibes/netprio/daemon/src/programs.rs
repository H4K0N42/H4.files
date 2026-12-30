//! Finds out which program a process belongs to.

use std::collections::HashMap;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};

const INTERPRETERS: [&str; 12] =
    ["python", "pypy", "node", "bun", "deno", "ruby", "perl", "bash", "zsh", "fish", "sh", "dash"];
const GENERIC: [&str; 12] =
    ["main", "__main__", "index", "run", "cli", "app", "server", "start", "bin", "dist", "src", "lib"];
const SCRIPTS: [&str; 9] = ["py", "js", "mjs", "cjs", "ts", "sh", "pl", "rb", "pyc"];

pub struct Identity {
    pub key: String,
    pub name: String,
}

impl Identity {
    fn new(key: &str, name: &str) -> Self {
        Self { key: key.to_lowercase(), name: name.to_owned() }
    }
}

fn read(pid: u32, name: &str) -> String {
    let mut content = Vec::with_capacity(1024);
    // The size of files in /proc is always 0, so asking for it first would be wasted.
    if let Ok(mut file) = fs::File::open(format!("/proc/{pid}/{name}")) {
        let _ = file.read_to_end(&mut content);
    }
    String::from_utf8(content).unwrap_or_else(|broken| String::from_utf8_lossy(broken.as_bytes()).into_owned())
}

fn split_arguments(line: &str) -> Vec<String> {
    let parts: Vec<&str> = line.split('\0').filter(|part| !part.is_empty()).collect();
    // Chromium overwrites its command line and separates everything with spaces.
    if let [only] = parts[..]
        && only.contains(" --")
    {
        return only.split(' ').map(str::to_owned).collect();
    }
    parts.into_iter().map(str::to_owned).collect()
}

fn arguments(pid: u32) -> Vec<String> {
    split_arguments(&read(pid, "cmdline"))
}

pub fn executable(pid: u32) -> String {
    let Ok(path) = fs::read_link(format!("/proc/{pid}/exe")) else { return String::new() };
    let path = path.to_string_lossy();
    path.strip_suffix(" (deleted)").unwrap_or(&path).to_owned()
}

/// Parent and start time. None if the process has ended, even if its parent has not noticed yet.
fn stat(pid: u32) -> Option<(u32, u64)> {
    let line = read(pid, "stat");
    let fields: Vec<&str> = line.rsplit_once(')')?.1.split_whitespace().collect();
    if matches!(*fields.first()?, "Z" | "X") {
        return None;
    }
    Some((fields.get(1)?.parse().ok()?, fields.get(19)?.parse().ok()?))
}

pub fn started(pid: u32) -> Option<u64> {
    stat(pid).map(|(_, started)| started)
}

pub fn processes() -> impl Iterator<Item = u32> {
    fs::read_dir("/proc").into_iter().flatten().flatten().filter_map(|entry| entry.file_name().to_str()?.parse().ok())
}

fn ancestors(mut pid: u32) -> Vec<u32> {
    let mut chain = Vec::new();
    while pid > 1 && chain.len() < 40 {
        chain.push(pid);
        pid = stat(pid).map_or(0, |(parent, _)| parent);
    }
    chain
}

fn base_name(path: &str) -> &str {
    path.rsplit('/').next().unwrap_or("")
}

/// The names Nix gives to the real program behind a wrapper, and endings nobody wants to read.
fn clean(name: &str) -> &str {
    let mut name = name;
    while let Some(inner) =
        name.strip_prefix('.').and_then(|inner| inner.trim_end_matches('_').strip_suffix("-wrapped"))
    {
        name = inner;
    }
    [".exe", ".EXE", ".bin"].iter().find_map(|ending| name.strip_suffix(ending)).unwrap_or(name)
}

fn stem(path: &Path) -> &str {
    path.file_stem().and_then(|stem| stem.to_str()).unwrap_or("")
}

fn script_name(args: &[String]) -> String {
    let mut rest = args.iter().skip(1);
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            "-m" => return rest.next().cloned().unwrap_or_default(),
            "-c" | "-e" => return String::new(),
            "-W" | "-X" | "-r" | "--require" | "--import" => {
                rest.next();
            }
            option if option.starts_with('-') => {}
            script => {
                let mut path = Path::new(script);
                while GENERIC.contains(&stem(path))
                    && let Some(parent) = path.parent().filter(|parent| parent.file_name().is_some())
                {
                    path = parent;
                }
                let is_script = path.extension().is_some_and(|ending| SCRIPTS.iter().any(|known| ending == *known));
                let name = if is_script { stem(path) } else { base_name(path.to_str().unwrap_or("")) };
                return name.to_owned();
            }
        }
    }
    String::new()
}

fn java(args: &[String]) -> Identity {
    if args.iter().any(|arg| arg.to_lowercase().contains("minecraft")) {
        return Identity::new("com.mojang.minecraft", "Minecraft");
    }
    match args.iter().skip_while(|arg| *arg != "-jar").nth(1) {
        Some(jar) => Identity::new(stem(Path::new(jar)), stem(Path::new(jar))),
        None => Identity::new("java", "Java"),
    }
}

fn is_interpreter(name: &str) -> bool {
    INTERPRETERS.contains(&name.trim_end_matches(|letter: char| letter.is_ascii_digit() || letter == '.'))
}

/// /nix/store/<hash>-discord-1.0/... -> discord
fn store_name(path: &str) -> Option<&str> {
    let package = path.strip_prefix("/nix/store/")?.split('/').next()?.get(33..)?;
    let version =
        package.match_indices('-').find(|(at, _)| package[at + 1..].starts_with(|c: char| c.is_ascii_digit()));
    Some(version.map_or(package, |(at, _)| &package[..at])).filter(|name| !name.is_empty())
}

/// .../app-flatpak-com.example.App-1234.scope -> com.example.App
fn flatpak(cgroup: &str) -> Option<String> {
    let (_, rest) = cgroup.split_once("app-flatpak-")?;
    let (app, number) = rest.split(".scope").next()?.rsplit_once('-')?;
    number.parse::<u64>().ok()?;
    Some(app.replace("\\x2d", "-"))
}

fn quoted<'a>(text: &'a str, field: &'a str) -> impl Iterator<Item = &'a str> {
    text.lines().filter_map(move |line| {
        let mut parts = line.split('"').skip(1).step_by(2);
        (parts.next()? == field).then(|| parts.next())?
    })
}

/// The library a game is installed in, according to Steam's libraryfolders.vdf.
fn library(folders: &str, app: u32) -> Option<&str> {
    let app = app.to_string();
    let mut path = None;
    for line in folders.lines() {
        let mut parts = line.split('"').skip(1).step_by(2);
        match (parts.next(), parts.next()) {
            (Some("path"), found) => path = found,
            (Some(field), Some(_)) if field == app => return path,
            _ => {}
        }
    }
    None
}

fn is_helper(args: &[String]) -> bool {
    args.iter().any(|arg| arg.starts_with("--type="))
}

/// The name of a program by its executable and its command line.
fn name_program(path: &str, args: &[String], comm: &str) -> Identity {
    let base = Some(clean(base_name(path))).filter(|base| !base.is_empty()).unwrap_or(clean(comm)).to_owned();
    let mut name = base.clone();
    if base == "java" {
        return java(args);
    }
    if base.starts_with("wine") {
        if let Some(windows) = args.iter().find(|arg| arg.to_lowercase().ends_with(".exe")) {
            name = clean(base_name(&windows.replace('\\', "/"))).to_owned();
        }
    } else if base == "electron" {
        let target = args.iter().skip(1).find(|arg| !arg.starts_with('-'));
        name = target.and_then(|target| store_name(target)).map_or_else(|| script_name(args), str::to_owned);
    } else if is_interpreter(&base) {
        name = script_name(args);
    } else if base.chars().all(|letter| letter.is_ascii_digit() || letter == '.')
        || ["coreutils", "busybox"].contains(&base.as_str())
    {
        name = args.first().map_or("", |first| clean(base_name(first))).to_owned();
    }
    match name.to_lowercase().as_str() {
        "steamwebhelper" => name = "steam".to_owned(),
        "" | "electron" | "socket process" => name = base,
        _ => {}
    }
    if name.is_empty() {
        name = "unknown".to_owned();
    }
    let mut shown = name.clone();
    if name == name.to_lowercase()
        && let Some(first) = name.chars().next()
    {
        shown = first.to_uppercase().chain(name.chars().skip(1)).collect();
    }
    Identity::new(&name, &shown)
}

pub struct Programs {
    steam: PathBuf,
    games: HashMap<u32, String>,
}

impl Programs {
    pub fn new(home: &Path) -> Self {
        Self { steam: home.join(".local/share/Steam/steamapps"), games: HashMap::new() }
    }

    fn game_name(&mut self, app: u32) -> String {
        if let Some(name) = self.games.get(&app) {
            return name.clone();
        }
        // The other libraries can be on disks that are asleep or not mounted, which would hold up everything.
        let libraries = fs::read_to_string(self.steam.join("libraryfolders.vdf")).unwrap_or_default();
        let folder = library(&libraries, app).map_or(self.steam.clone(), |path| Path::new(path).join("steamapps"));
        let manifest = fs::read(folder.join(format!("appmanifest_{app}.acf"))).unwrap_or_default();
        if let Some(name) = quoted(&String::from_utf8_lossy(&manifest), "name").next() {
            self.games.insert(app, name.to_owned());
            return name.to_owned();
        }
        format!("Steam game {app}")
    }

    pub fn identify(&mut self, pid: u32, comm: &str) -> Identity {
        let path = executable(pid);
        let mut args = arguments(pid);
        if path.is_empty() && args.is_empty() {
            let name = Some(clean(comm)).filter(|name| !name.is_empty()).unwrap_or("unknown");
            return Identity::new(name, name);
        }

        let chain = ancestors(pid);
        for other in &chain {
            let line = arguments(*other);
            if line.iter().any(|arg| arg == "SteamLaunch")
                && let Some(app) = line.iter().find_map(|arg| arg.strip_prefix("AppId=")?.parse().ok())
            {
                return Identity::new(&format!("steam_app_{app}"), &self.game_name(app));
            }
        }
        if let Some(app) = flatpak(&read(pid, "cgroup")) {
            return Identity::new(&app, app.rsplit('.').next().unwrap_or(&app));
        }
        if is_helper(&args) {
            let main = chain.iter().skip(1).find_map(|other| {
                let line = arguments(*other);
                (!is_helper(&line) && executable(*other) == path).then_some(line)
            });
            args = main.unwrap_or(args);
        }
        name_program(&path, &args, comm)
    }

    /// Like identify, but for X11 windows, whose process is the X server for all of them.
    pub fn identify_window(&mut self, pid: Option<u32>, app_id: &str, known: impl Fn(&str) -> bool) -> Option<String> {
        if let Some(pid) = pid
            && !base_name(&executable(pid)).to_lowercase().contains("wayland")
        {
            return Some(self.identify(pid, "").key);
        }
        let wanted = clean(app_id).to_lowercase();
        if wanted.is_empty() {
            return None;
        }
        if known(&wanted) {
            return Some(wanted);
        }
        match processes().find(|pid| clean(base_name(&executable(*pid))).to_lowercase() == wanted) {
            Some(pid) => Some(self.identify(pid, "").key),
            None => Some(wanted),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn key(path: &str, line: &str) -> String {
        name_program(path, &split_arguments(&line.replace(' ', "\0")), "").key
    }

    #[test]
    fn names_programs() {
        for (path, line, expected) in [
            ("/nix/store/abc/bin/.firefox-wrapped", "firefox", "firefox"),
            ("/nix/store/abc/bin/..obs-wrapped-wrapped_", "obs", "obs"),
            ("/run/python3.13", "python3 -B -W ignore /home/a/clipper/clipper.py --x", "clipper"),
            ("/run/python3.13", "python3 -m http.server", "http.server"),
            ("/run/python3.13", "python3 -c pass", "python3.13"),
            ("/run/node", "node --require a.js /opt/tool/dist/index.js", "tool"),
            ("/run/bash", "bash /home/a/update.sh", "update"),
            ("/home/a/.local/share/claude/versions/2.1.7", "claude --resume", "claude"),
            ("/run/coreutils", "/bin/cat", "cat"),
            ("/home/a/.steam/steamwebhelper", "steamwebhelper --type=renderer", "steam"),
            ("/run/wine64-preloader", r"C:\Games\Tool.exe -x", "tool"),
            ("/run/java", "java -cp x net.minecraft.client.Main", "com.mojang.minecraft"),
            ("/run/java", "java -jar /opt/Server.jar", "server"),
            (
                "/nix/store/x/libexec/electron/electron",
                "electron --flag /nix/store/0123456789abcdef0123456789abcdef-obsidian-1.7.7/share/app.asar",
                "obsidian",
            ),
        ] {
            assert_eq!(key(path, line), expected, "{path} {line}");
        }
        assert_eq!(name_program("/run/steam", &[], "").name, "Steam");
        assert_eq!(name_program("/run/Discord", &[], "").name, "Discord");
    }

    #[test]
    fn splits_the_command_line_of_chromium() {
        assert_eq!(split_arguments("/opt/chrome --type=utility --x\0\0"), ["/opt/chrome", "--type=utility", "--x"]);
        assert_eq!(split_arguments("a b\0c\0"), ["a b", "c"]);
    }

    #[test]
    fn reads_names_from_other_sources() {
        let cgroup = "0::/user.slice/app-flatpak-org.my\\x2dapp.App-4242.scope\n";
        assert_eq!(flatpak(cgroup).as_deref(), Some("org.my-app.App"));
        assert_eq!(flatpak("0::/user.slice/other.scope"), None);
        let manifest = "\"AppState\"\n{\n\t\"appid\"\t\t\"620\"\n\t\"name\"\t\t\"Portal 2\"\n}";
        assert_eq!(quoted(manifest, "name").next(), Some("Portal 2"));
        let folders = "\"0\"\n\"path\"\t\t\"/a\"\n\"apps\"\n{\n\t\"62\"\t\t\"1\"\n}\n\"1\"\n\"path\"\t\t\"/b c\"\n\"apps\"\n{\n\t\"620\"\t\t\"5\"\n}";
        assert_eq!(
            [library(folders, 62), library(folders, 620), library(folders, 6)],
            [Some("/a"), Some("/b c"), None]
        );
        assert!(started(std::process::id()).is_some());
        assert!(!executable(std::process::id()).is_empty());
    }
}
