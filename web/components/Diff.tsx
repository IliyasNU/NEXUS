"use client";

import { ChevronRight, Download } from "lucide-react";
import { useMemo, useState } from "react";
import useSWR from "swr";
import { download, picture, useApi } from "@/lib/api";
import { readDiff } from "@/lib/diff";
import type { ChangedFile, Changes } from "@/lib/types";
import { t } from "@/strings/ru";
import css from "./diff.module.css";
import { ActionButton, Dialog, Empty, Pending } from "./ui";

const LARGE = 600; // lines that are shown without asking
const STEP = 5_000; // and how many more with every click, so that the browser keeps up
const PICTURE = /\.(png|jpe?g|gif|webp|avif|bmp|ico|svg)$/i;

const Numbers = ({ file }: { file: ChangedFile }) => (
  <>
    <span className={`num ${css.added}`}>+{file.added}</span>
    <span className={`num ${css.deleted}`}>−{file.deleted}</span>
  </>
);

/** What changed, file by file. `source` is the path after /api/diff/, such as "run/run_123". */
export function DiffView({ source, live }: { source: string; live?: boolean }) {
  // Finished work never changes, so it is read once.
  const { data, error } = useApi<Changes>(`/api/diff/${source}`, live ? { refreshInterval: 5000 } : undefined);
  if (!data) return <Pending error={error} />;
  if (!data.files.length) return <Empty>{live ? t.diff.noneYet : t.diff.none}</Empty>;
  return (
    <div className="stack">
      <div>
        <ActionButton className="btn small" action={() => download(`/api/archive/${source}`)}>
          <Download size={14} aria-hidden />
          {t.diff.archive}
        </ActionButton>
      </div>
      {data.files.length > 1 && (
        <nav className={css.files} aria-label={t.diff.title}>
          {data.files.map((f, i) => (
            <a key={f.path} href={`#file-${i}`}>
              <code className="clip">{f.path}</code>
              <Numbers file={f} />
            </a>
          ))}
        </nav>
      )}
      {data.files.map((f, i) => (
        <OneFile key={f.path} id={`file-${i}`} file={f} source={source} live={live} />
      ))}
    </div>
  );
}

function OneFile({ id, file, source, live }: { id: string; file: ChangedFile; source: string; live?: boolean }) {
  const [whole, setWhole] = useState(false);
  const alone = whole ? `/api/diff/${source}?path=${encodeURIComponent(file.path)}` : null;
  const { data, error } = useApi<Changes>(alone, live ? { refreshInterval: 5000 } : undefined);
  const { diff, cut } = data?.files[0] ?? file;
  const { binary, modes, lines } = useMemo(() => readDiff(diff), [diff]);
  // Only grows: what somebody is reading does not disappear when the file gets longer.
  const [limit, setLimit] = useState(lines.length <= LARGE ? LARGE : 0);
  const shown = PICTURE.test(file.path);
  const address = `/api/file/${source}?path=${encodeURIComponent(file.path)}`;
  const note = binary && shown ? "" : binary ? t.diff.binary : lines.length || cut ? "" : modes.length ? t.diff.modes(modes) : t.diff.empty;
  return (
    <details className={css.file} id={id} open>
      <summary>
        <ChevronRight size={14} aria-hidden />
        <code className="grow clip">{file.path}</code>
        <span className="faint">{t.diff.status[file.status] ?? file.status}</span>
        <Numbers file={file} />
        <ActionButton
          className="btn small quiet icon"
          aria-label={`${t.diff.download}: ${file.path}`}
          title={t.diff.download}
          action={() => download(file.status === "D" ? `${address}&before=true` : address, file.path.split("/").pop())}
        >
          <Download size={14} aria-hidden />
        </ActionButton>
      </summary>
      {shown && (
        <div className={css.pictures}>
          {file.status !== "A" && <Picture address={`${address}&before=true`} name={t.diff.before} />}
          {file.status !== "D" && <Picture address={address} name={t.diff.after} />}
        </div>
      )}
      {note && <p className={`hint ${css.note}`}>{note}</p>}
      {limit > 0 && lines.length > 0 && (
        <div className={css.lines}>
          <table>
            <tbody>
              {lines.slice(0, limit).map((line, i) =>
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
      )}
      {lines.length > limit ? (
        <button type="button" className="btn quiet" onClick={() => setLimit(limit + STEP)}>
          {limit ? t.diff.more(lines.length - limit) : t.diff.large(file.added + file.deleted)}
        </button>
      ) : cut && data ? (
        <p className={`hint ${css.note}`}>{t.diff.cut}</p>
      ) : (
        cut && (
          <button
            type="button"
            className="btn quiet"
            disabled={whole && !error}
            onClick={() => {
              setWhole(true);
              setLimit(limit + STEP);
            }}
          >
            {t.diff.whole}
          </button>
        )
      )}
      {error && <Pending error={error} />}
    </details>
  );
}

function Picture({ address, name }: { address: string; name: string }) {
  const { data, error } = useSWR(address, picture, { revalidateOnFocus: false });
  return (
    <figure>
      <figcaption className="hint">{name}</figcaption>
      {data ? <img src={data} alt={name} /> : <Pending error={error} />}
    </figure>
  );
}

export function DiffDialog({ source, title, onClose }: { source: string; title: string; onClose: () => void }) {
  return (
    <Dialog title={title} onClose={onClose} wide>
      <DiffView source={source} />
    </Dialog>
  );
}
