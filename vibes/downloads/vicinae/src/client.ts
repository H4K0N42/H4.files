import http from "node:http";

export type Hit = {
  path: string;
  name: string;
  kind: string;
  size: number;
  mtime: number;
  added: number;
  score: number;
  caption: string;
  thumb: string | null;
  preview: string | null;
  page: number | null;
  snippet: string;
  copies: string[];
};

export type Status = { files: number; contents: number; waiting: number; uncaptioned: number; paused: string | null };

const socketPath = `${process.env.XDG_RUNTIME_DIR ?? `/run/user/${process.getuid?.()}`}/download-search.sock`;

export function request<T>(route: string, params: Record<string, string> = {}, signal?: AbortSignal): Promise<T> {
  return new Promise((resolve, reject) => {
    const req = http.get({ socketPath, path: `${route}?${new URLSearchParams(params)}`, signal }, (res) => {
      const parts: Buffer[] = [];
      res.on("data", (c) => parts.push(c));
      res.on("error", reject);
      res.on("end", () => {
        try {
          const body = JSON.parse(Buffer.concat(parts).toString("utf8"));
          if (res.statusCode === 200) resolve(body);
          else reject(new Error(body.error));
        } catch (e) {
          reject(e);
        }
      });
    });
    req.on("error", reject);
  });
}
