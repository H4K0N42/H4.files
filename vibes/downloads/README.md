# Downloads sortieren und durchsuchen

```
dl sort            Vorschau, Rückfrage, verschieben nach ~/Downloads++
dl undo            letzten Sortierlauf zurücknehmen
dl search WORTE    Suche im Terminal
dl status          Stand des Suchindex
```

Bei jedem Login verschiebt `run.sh` alles, was seit 7 Tagen unverändert in `~/Downloads` liegt. Bei Ordnern zählt die
neueste Datei darin.

Suche in Vicinae: `Super+A`. Enter kopiert Dateien (bei Bildern den Bildinhalt im Originalformat), öffnet Ordner direkt in der Liste und entpackt Archive
vorher in einen Ordner gleichen Namens. Strg+Enter öffnet mit dem Standardprogramm, Strg+Umschalt+C kopiert Ordner und Archive
und Bilder als Datei.

- `dl.py`: Kommandozeile. Regeln stehen in `sort_config.json`. Ordner werden nur als Ganzes nach `Directories` verschoben.
- `search/server.py`: Suchdienst (`run.sh`, gestartet aus `startup.kdl`), überwacht die Ordner und startet bei Änderungen den Indexer.
- `search/indexer.py`: Text, OCR (RapidOCR), Bild-Embeddings (SigLIP2), Text-Embeddings (multilingual-e5-small) und
  Bildbeschreibungen über Ollama (`qwen3.5`, änderbar mit `DL_VISION_MODEL`).
- `vicinae/`: Erweiterung für die Suchoberfläche.
- `search/load.py`: bremst den Index, sobald andere Programme CPU, GPU oder RAM brauchen.

Erweiterung, Modelle und `dl` sind in `nix/desktop/home-manager/vibes/downloads.nix` deklariert, die Python-Pakete in `shell.nix`.
Änderungen an der Python-Suche wirken beim nächsten Start, an Erweiterung, `dl`-Befehl, Modellen und `shell.nix` nach `nh home switch`. Ollama mit `qwen3.5` wird vorausgesetzt.

Index und Sortierprotokolle liegen in `~/.local/share/download-search`, Vorschaubilder in `~/.cache/download-search`,
also nie in diesem (öffentlichen) Repo.
In heruntergeladenen Ordnern mit mehr als 80 Bildern (Texturpakete) werden Bilder nur nach Namen gefunden.

```
tail -f ~/.local/share/download-search/server.log
pkill -f downloads/search/server.py    # startet nach 5 Sekunden neu
cd ~/H4.files/vibes/downloads && ../../scripts/env.sh python3 -B search/indexer.py --retry-failed
```
