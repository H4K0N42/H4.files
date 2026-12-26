import { spawn } from "node:child_process";
import { open as openFile } from "node:fs/promises";
import { homedir } from "node:os";
import { basename, dirname, extname } from "node:path";
import { pathToFileURL } from "node:url";
import { useEffect, useState } from "react";
import {
  Action,
  ActionPanel,
  Clipboard,
  Color,
  Icon,
  Image,
  List,
  Toast,
  closeMainWindow,
  open,
  showToast,
  useNavigation,
} from "@vicinae/api";
import { type Hit, type Status, request } from "./client";

const KINDS: Record<string, { label: string; color: Color }> = {
  image: { label: "Bild", color: Color.Blue },
  video: { label: "Video", color: Color.Magenta },
  audio: { label: "Audio", color: Color.Orange },
  pdf: { label: "PDF", color: Color.Red },
  document: { label: "Dokument", color: Color.Green },
  note: { label: "Supernote", color: Color.Yellow },
  folder: { label: "Ordner", color: Color.Yellow },
  archive: { label: "Archiv", color: Color.SecondaryText },
  code: { label: "Code", color: Color.SecondaryText },
  other: { label: "Datei", color: Color.SecondaryText },
};

const FILTERS = [
  ["", "Alles"],
  ["image", "Bilder"],
  ["docs", "Dokumente"],
  ["note", "Supernote"],
  ["video", "Videos"],
  ["audio", "Audio"],
  ["folder", "Ordner"],
  ["archive", "Archive"],
  ["other", "Sonstiges"],
];

const short = (p: string) => p.replace(homedir(), "~");

function fileSize(n: number) {
  if (n < 1024) return `${n} B`;
  const i = Math.min(Math.floor(Math.log(n) / Math.log(1024)), 4);
  return `${(n / 1024 ** i).toLocaleString("de-DE", { maximumFractionDigits: 1 })} ${"BKMGT"[i]}B`;
}

const withoutKeywords = (t: string) => t.replace(/\n*\**Schlagwörter:.*/g, "").trim();

const facts = (h: Hit) =>
  [
    (KINDS[h.kind] ?? KINDS.other).label,
    h.kind === "folder" ? "" : fileSize(h.size),
    new Date(h.added * 1000).toLocaleDateString("de-DE", { dateStyle: "medium" }),
    h.copies.length ? `${h.copies.length + 1}× vorhanden` : "",
    short(dirname(h.path)),
  ]
    .filter(Boolean)
    .join(" · ");

function markdown(h: Hit, details: boolean) {
  const trim = details ? (t: string) => t : withoutKeywords;
  const parts: string[] = [];
  if (h.preview) parts.push(`![](${pathToFileURL(h.preview)})`);
  const inCaption = h.snippet !== "" && h.caption.startsWith(h.snippet.slice(0, 200));
  if (h.snippet && (h.page || !inCaption)) {
    const text = trim(h.snippet)
      .replace(/[\\`*_#<>[\]|~]/g, "\\$&")
      .replace(/\n+/g, "  \n");
    parts.push(`${h.page ? `**Seite ${h.page}**\n\n` : ""}${text}`);
  }
  const pageOnly = h.page && h.snippet && (inCaption || (h.kind === "note" && !details));
  if (h.caption && !pageOnly) parts.push(trim(h.caption));
  if (!details) parts.push(`*${facts(h).replace(/[\\`*_<>[\]]/g, "\\$&")}*`);
  return parts.join("\n\n");
}

const isArchive = (h: Hit) => /\.(zip|rar|7z|tar|tgz|tbz2|txz|tar\.\w+)$/i.test(h.name) && h.kind !== "folder";

async function copyHit(h: Hit) {
  await Clipboard.copy({ file: h.path });
  await closeMainWindow();
}

const IMAGE_TYPES: Record<string, string> = {
  jpg: "jpeg",
  tif: "tiff",
  svg: "svg+xml",
  ico: "vnd.microsoft.icon",
};

async function copyImage(h: Hit) {
  try {
    const ext = extname(h.path).slice(1).toLowerCase();
    const file = await openFile(h.path);
    try {
      await new Promise<void>((resolve, reject) => {
        const copy = spawn("wl-copy", ["--type", `image/${IMAGE_TYPES[ext] ?? ext}`], {
          stdio: [file.fd, "ignore", "ignore"],
        });
        copy.on("error", reject);
        copy.on("exit", (code) => (code === 0 ? resolve() : reject(new Error(`wl-copy: ${code}`))));
      });
    } finally {
      await file.close();
    }
    await closeMainWindow();
  } catch (e) {
    await showToast({ style: Toast.Style.Failure, title: "Kopieren fehlgeschlagen", message: String(e) });
  }
}

async function openHit(h: Hit) {
  try {
    if (h.kind === "note") {
      await showToast({ style: Toast.Style.Animated, title: "Notiz wird umgewandelt" });
      await open((await request<{ path: string }>("/note-pdf", { path: h.path })).path);
    } else {
      await open(h.path);
    }
    await closeMainWindow();
  } catch (e) {
    await showToast({ style: Toast.Style.Failure, title: "Öffnen fehlgeschlagen", message: String(e) });
  }
}

function Results({ similarTo, folder }: { similarTo?: Hit; folder?: string }) {
  const { push } = useNavigation();
  const [total, setTotal] = useState(0);
  const local = similarTo !== undefined || folder !== undefined;
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("");
  const [items, setItems] = useState<Hit[]>([]);
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);
  const [details, setDetails] = useState(false);

  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    const result: Promise<{ items: Hit[]; total?: number }> = folder
      ? request("/list", { path: folder }, abort.signal)
      : similarTo
        ? request("/similar", { path: similarTo.path }, abort.signal)
        : request("/search", { q: query, kind }, abort.signal);
    result
      .then((r) => {
        setItems(r.items);
        setTotal(r.total ?? r.items.length);
        setError(undefined);
        setLoading(false);
      })
      .catch((e) => {
        if (abort.signal.aborted) return;
        setError(String(e.message ?? e));
        setItems([]);
        setLoading(false);
      });
    return () => abort.abort();
  }, [query, kind, reload, similarTo, folder]);

  useEffect(() => {
    request<Status>("/status").then(setStatus, () => {});
  }, [reload]);

  const unindexed = items.some((h) => !h.preview && ["image", "pdf", "video"].includes(h.kind));
  useEffect(() => {
    if (!folder || !unindexed || reload >= 10) return;
    const timer = setTimeout(() => setReload((n) => n + 1), 3000);
    return () => clearTimeout(timer);
  }, [folder, unindexed, reload]);

  async function unpackHit(h: Hit) {
    const toast = await showToast({ style: Toast.Style.Animated, title: "Wird entpackt", message: h.name });
    try {
      const r = await request<{ path: string; fresh: boolean }>("/unpack", { path: h.path });
      toast.style = Toast.Style.Success;
      toast.title = r.fresh ? "Entpackt" : "War schon entpackt";
      push(<Results folder={r.path} />);
    } catch (e) {
      toast.style = Toast.Style.Failure;
      toast.title = "Entpacken fehlgeschlagen";
      toast.message = e instanceof Error ? e.message : String(e);
    }
  }

  const open_ = status ? status.waiting + status.uncaptioned : 0;
  const subtitle = folder
    ? total > items.length
      ? `die ersten ${items.length} von ${total}`
      : String(total)
    : open_ > 0
      ? `Index ${status?.paused ? "pausiert" : "läuft noch"}, ${open_} Dateien offen`
      : String(items.length);

  return (
    <List
      isLoading={loading}
      isShowingDetail={items.length > 0}
      filtering={local}
      onSearchTextChange={local ? undefined : setQuery}
      navigationTitle={folder ? short(folder) : similarTo ? `Ähnlich wie ${similarTo.name}` : "Downloads"}
      searchBarPlaceholder={
        folder ? `In ${basename(folder)} filtern` : similarTo ? "Treffer filtern" : "Was suchst du?"
      }
      searchBarAccessory={
        local ? undefined : (
          <List.Dropdown tooltip="Dateityp" onChange={setKind}>
            {FILTERS.map(([value, title]) => (
              <List.Dropdown.Item key={value} title={title} value={value} />
            ))}
          </List.Dropdown>
        )
      }
    >
      <List.EmptyView
        icon={error ? Icon.Warning : Icon.MagnifyingGlass}
        title={
          error
            ? "Suchdienst nicht erreichbar"
            : loading
              ? "Suche"
              : folder
                ? "Keine Treffer in diesem Ordner"
                : "Nichts gefunden"
        }
        description={error ? "bash ~/scripts/downloads/run.sh" : undefined}
      />
      <List.Section
        title={folder ? basename(folder) : query || similarTo ? "Treffer" : "Neueste zuerst"}
        subtitle={subtitle}
      >
        {items.map((h) => {
          const k = KINDS[h.kind] ?? KINDS.other;
          return (
            <List.Item
              key={h.path}
              id={h.path}
              title={h.name}
              icon={
                h.thumb
                  ? { source: pathToFileURL(h.thumb).href, mask: Image.Mask.RoundedRectangle }
                  : { fileIcon: h.path }
              }
              dragContent={{ file: h.path }}
              detail={
                <List.Item.Detail
                  markdown={markdown(h, details)}
                  metadata={
                    details && (
                      <List.Item.Detail.Metadata>
                        <List.Item.Detail.Metadata.TagList title="Typ">
                          <List.Item.Detail.Metadata.TagList.Item text={k.label} color={k.color} />
                        </List.Item.Detail.Metadata.TagList>
                        <List.Item.Detail.Metadata.Label title="Ort" text={short(dirname(h.path))} />
                        <List.Item.Detail.Metadata.Label
                          title="Geladen"
                          text={new Date(h.added * 1000).toLocaleString("de-DE", {
                            dateStyle: "medium",
                            timeStyle: "short",
                          })}
                        />
                        {h.kind !== "folder" && (
                          <List.Item.Detail.Metadata.Label title="Größe" text={fileSize(h.size)} />
                        )}
                        {h.copies.length > 0 && (
                          <List.Item.Detail.Metadata.Label title="Kopien" text={h.copies.map(short).join(", ")} />
                        )}
                      </List.Item.Detail.Metadata>
                    )
                  }
                />
              }
              actions={
                <ActionPanel>
                  {h.kind === "folder" ? (
                    <Action.Push title="Ordner ansehen" icon={Icon.Folder} target={<Results folder={h.path} />} />
                  ) : isArchive(h) ? (
                    <Action title="Entpacken und ansehen" icon={Icon.Folder} onAction={() => unpackHit(h)} />
                  ) : h.kind === "image" ? (
                    <Action title="Bild kopieren" icon={Icon.Image} onAction={() => copyImage(h)} />
                  ) : (
                    <Action title="Kopieren" icon={Icon.CopyClipboard} onAction={() => copyHit(h)} />
                  )}
                  <Action
                    title={h.kind === "note" ? "Als PDF öffnen" : "Öffnen"}
                    icon={Icon.Eye}
                    shortcut={{ modifiers: ["ctrl"], key: "return" }}
                    onAction={() => openHit(h)}
                  />
                  {(h.kind === "folder" || h.kind === "image" || isArchive(h)) && (
                    <Action
                      title={h.kind === "image" ? "Als Datei kopieren" : "Kopieren"}
                      icon={Icon.CopyClipboard}
                      shortcut={{ modifiers: ["ctrl", "shift"], key: "c" }}
                      onAction={() => copyHit(h)}
                    />
                  )}
                  <Action.ShowInFinder title="Im Ordner zeigen" path={h.path} />
                  <Action.CopyToClipboard
                    title="Pfad kopieren"
                    content={h.path}
                    shortcut={{ modifiers: ["ctrl", "shift"], key: "," }}
                  />
                  <Action.Push
                    title="Ähnliche Dateien"
                    icon={Icon.MagnifyingGlass}
                    shortcut={{ modifiers: ["ctrl"], key: "d" }}
                    target={<Results similarTo={h} />}
                  />
                  <Action
                    title={details ? "Weniger Angaben" : "Alle Angaben"}
                    icon={Icon.Info01}
                    shortcut={{ modifiers: ["ctrl"], key: "i" }}
                    onAction={() => setDetails((d) => !d)}
                  />
                  <Action.OpenWith title="Öffnen mit" path={h.path} />
                  <Action.Trash
                    title="In den Papierkorb"
                    paths={h.path}
                    shortcut={{ modifiers: ["ctrl"], key: "x" }}
                    onTrash={() => setReload((n) => n + 1)}
                  />
                </ActionPanel>
              }
            />
          );
        })}
      </List.Section>
    </List>
  );
}

export default function Command() {
  return <Results />;
}
