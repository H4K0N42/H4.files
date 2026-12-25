import { homedir } from "node:os";
import { dirname } from "node:path";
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

function markdown(h: Hit) {
  const parts: string[] = [];
  if (h.thumb) parts.push(`![](${pathToFileURL(h.thumb)})`);
  if (h.snippet) {
    const text = h.snippet.replace(/[\\`*_#<>[\]|~]/g, "\\$&").replace(/\n+/g, "  \n");
    parts.push(`${h.page ? `**Seite ${h.page}**\n\n` : ""}${text}`);
  }
  if (h.caption && !h.caption.startsWith(h.snippet.slice(0, 60) || "\0")) parts.push(h.caption);
  return parts.join("\n\n");
}

async function copyHit(h: Hit) {
  await Clipboard.copy({ file: h.path });
  await closeMainWindow();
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

function Results({ similarTo }: { similarTo?: Hit }) {
  const [query, setQuery] = useState("");
  const [kind, setKind] = useState("");
  const [items, setItems] = useState<Hit[]>([]);
  const [status, setStatus] = useState<Status>();
  const [error, setError] = useState<string>();
  const [loading, setLoading] = useState(true);
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const abort = new AbortController();
    setLoading(true);
    const result = similarTo
      ? request<{ items: Hit[] }>("/similar", { path: similarTo.path }, abort.signal)
      : request<{ items: Hit[] }>("/search", { q: query, kind }, abort.signal);
    result
      .then((r) => {
        setItems(r.items);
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
  }, [query, kind, reload, similarTo]);

  useEffect(() => {
    request<Status>("/status").then(setStatus, () => {});
  }, [reload]);

  const open_ = status ? status.waiting + status.uncaptioned : 0;
  const subtitle = open_ > 0 ? `Index ${status?.paused ? "pausiert" : "läuft noch"}, ${open_} Dateien offen` : String(items.length);

  return (
    <List
      isLoading={loading}
      isShowingDetail={items.length > 0}
      filtering={similarTo !== undefined}
      onSearchTextChange={similarTo ? undefined : setQuery}
      navigationTitle={similarTo ? `Ähnlich wie ${similarTo.name}` : "Downloads"}
      searchBarPlaceholder={similarTo ? "Treffer filtern" : "Was suchst du? z. B. „Ableitung Produktregel“"}
      searchBarAccessory={
        similarTo ? undefined : (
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
        title={error ? "Suchdienst nicht erreichbar" : loading ? "Suche" : "Nichts gefunden"}
        description={error ? "bash ~/scripts/downloads/run.sh" : undefined}
      />
      <List.Section title={query || similarTo ? "Treffer" : "Neueste zuerst"} subtitle={subtitle}>
        {items.map((h) => {
          const k = KINDS[h.kind] ?? KINDS.other;
          return (
            <List.Item
              key={h.path}
              id={h.path}
              title={h.name}
              icon={h.thumb ? { source: pathToFileURL(h.thumb).href, mask: Image.Mask.RoundedRectangle } : { fileIcon: h.path }}
              dragContent={{ file: h.path }}
              detail={
                <List.Item.Detail
                  markdown={markdown(h)}
                  metadata={
                    <List.Item.Detail.Metadata>
                      <List.Item.Detail.Metadata.TagList title="Typ">
                        <List.Item.Detail.Metadata.TagList.Item text={k.label} color={k.color} />
                      </List.Item.Detail.Metadata.TagList>
                      <List.Item.Detail.Metadata.Label title="Ort" text={short(dirname(h.path))} />
                      <List.Item.Detail.Metadata.Label
                        title="Geladen"
                        text={new Date(h.added * 1000).toLocaleString("de-DE", { dateStyle: "medium", timeStyle: "short" })}
                      />
                      {h.kind !== "folder" && (
                        <List.Item.Detail.Metadata.Label title="Größe" text={fileSize(h.size)} />
                      )}
                      {h.copies.length > 0 && (
                        <List.Item.Detail.Metadata.Label title="Kopien" text={h.copies.map(short).join(", ")} />
                      )}
                    </List.Item.Detail.Metadata>
                  }
                />
              }
              actions={
                <ActionPanel>
                  <Action title="Kopieren" icon={Icon.CopyClipboard} onAction={() => copyHit(h)} />
                  <Action
                    title={h.kind === "note" ? "Als PDF öffnen" : "Öffnen"}
                    icon={Icon.Eye}
                    shortcut={{ modifiers: ["ctrl"], key: "return" }}
                    onAction={() => openHit(h)}
                  />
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
