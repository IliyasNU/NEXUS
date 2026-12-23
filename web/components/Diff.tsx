"use client";

import { ChevronRight } from "lucide-react";
import { useMemo, useState } from "react";
import { useApi } from "@/lib/api";
import { type FileDiff, parseDiff } from "@/lib/diff";
import type { Changes } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "./diff.module.css";
import { Dialog, Empty, Pending } from "./ui";

const LARGE = 600;
type File = Changes["files"][number];

const Numbers = ({ file }: { file: File }) => (
  <>
    <span className={`num ${css.added}`}>+{file.added}</span>
    <span className={`num ${css.deleted}`}>−{file.deleted}</span>
  </>
);

/** What changed, file by file. `source` is the path after /api/diff/, such as "run/run_123". */
export function DiffView({ source, live }: { source: string; live?: boolean }) {
  // Finished work never changes, so it is read once.
  const { data, error } = useApi<Changes>(`/api/diff/${source}`, live ? { refreshInterval: 5000 } : undefined);
  const parsed = useMemo(() => new Map(parseDiff(data?.diff ?? "").map((f) => [f.path, f])), [data?.diff]);
  if (!data) return <Pending error={error} />;
  if (!data.files.length) return <Empty>{t.diff.none}</Empty>;
  return (
    <div className="stack">
      {data.files.length > 1 && (
        <nav className={css.files} aria-label={t.diff.title}>
          {data.files.map((f) => (
            <a key={f.path} href={`#file-${f.path}`}>
              <code className="clip">{f.path}</code>
              <Numbers file={f} />
            </a>
          ))}
        </nav>
      )}
      {data.files.map((f) => (
        <OneFile key={f.path} file={f} diff={parsed.get(f.path)} />
      ))}
      {data.truncated && <p className="hint">{t.diff.truncated}</p>}
    </div>
  );
}

function OneFile({ file, diff }: { file: File; diff?: FileDiff }) {
  const size = diff?.lines.length ?? 0;
  const [all, setAll] = useState(size <= LARGE);
  return (
    <details className={css.file} id={`file-${file.path}`} open>
      <summary>
        <ChevronRight size={14} aria-hidden />
        <code className="grow clip">{file.path}</code>
        <span className="faint">{t.diff.status[file.status] ?? file.status}</span>
        <Numbers file={file} />
      </summary>
      {diff?.binary ? (
        <p className="hint" style={{ padding: 12 }}>
          {t.diff.binary}
        </p>
      ) : all ? (
        <div className={css.lines}>
          <table>
            <tbody>
              {diff?.lines.map((line, i) =>
                line.kind === "hunk" ? (
                  <tr key={i} className={css.hunk}>
                    <td colSpan={4}>{line.text || "⋯"}</td>
                  </tr>
                ) : (
                  <tr key={i} className={line.kind === "same" ? undefined : css[line.kind]}>
                    <td className={css.n}>{line.old}</td>
                    <td className={css.n}>{line.new}</td>
                    <td className={css.sign}>{{ plus: "+", minus: "−", same: "" }[line.kind]}</td>
                    <td className={css.text}>{line.text}</td>
                  </tr>
                ),
              )}
            </tbody>
          </table>
        </div>
      ) : (
        <button type="button" className="btn quiet" onClick={() => setAll(true)}>
          {t.diff.large(size)}
        </button>
      )}
    </details>
  );
}

export function DiffDialog({ source, title, onClose }: { source: string; title: string; onClose: () => void }) {
  return (
    <Dialog title={title} onClose={onClose} wide>
      <DiffView source={source} />
    </Dialog>
  );
}
