import { Fragment, type ReactNode, useState } from "react";
import { ru } from "../i18n/ru";

/**
 * Safe pure-React Markdown renderer adapted from NEXUS 1.
 * Every piece of agent output becomes React text nodes — NEVER dangerouslySetInnerHTML or innerHTML.
 * Only explicit http(s) links become clickable anchors.
 */
export function Markdown({ text }: { text: string }) {
  return <div className="md">{blocks(text.replace(/\r/g, "").split("\n"))}</div>;
}

const MAX_DEPTH = 12;
const ITEM_RE = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const TABLE_RULE_RE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;

function splitCells(row: string): string[] {
  return row
    .trim()
    .replace(/^\||\|$/g, "")
    .split(/(?<!\\)\|/)
    .map((x) => x.trim().replace(/\\\|/g, "|"));
}

function CodeBlock({ lang, code }: { lang: string; code: string }) {
  const [copied, setCopied] = useState(false);

  const onCopy = () => {
    void navigator.clipboard?.writeText(code).then(() => {
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    });
  };

  return (
    <figure className="md-code">
      <div className="md-code-head">
        <span>{lang || "код"}</span>
        <button type="button" className="btn btn-ghost btn-sm" onClick={onCopy}>
          {copied ? ru.copied : ru.copy}
        </button>
      </div>
      <pre>
        <code>{code}</code>
      </pre>
    </figure>
  );
}

function blocks(lines: string[], depth = 0): ReactNode[] {
  if (depth > MAX_DEPTH) return [<p key="deep">{lines.join("\n")}</p>];
  const out: ReactNode[] = [];
  let at = 0;

  const take = (fits: (line: string) => boolean) => {
    const from = at;
    while (at < lines.length && fits(lines[at] ?? "")) at++;
    return lines.slice(from, at);
  };

  while (at < lines.length) {
    const line = lines[at] ?? "";
    const fence = /^\s*(`{3,}|~{3,})(.*)$/.exec(line);
    const heading = /^\s{0,3}(#{1,6})\s+(.*?)\s*#*$/.exec(line);

    if (!line.trim()) {
      at++;
    } else if (fence) {
      const marker = fence[1] ?? "```";
      const lang = (fence[2] ?? "").trim();
      at++;
      const code = take((x) => !x.trim().startsWith(marker)).join("\n");
      if (at < lines.length) at++;
      out.push(<CodeBlock key={at} lang={lang} code={code} />);
    } else if (heading) {
      at++;
      out.push(<h3 key={at}>{inline(heading[2] ?? "")}</h3>);
    } else if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) {
      at++;
      out.push(<hr key={at} />);
    } else if (/^\s{0,3}>/.test(line)) {
      const inner = take((x) => /^\s{0,3}>/.test(x)).map((x) => x.replace(/^\s{0,3}>\s?/, ""));
      out.push(<blockquote key={at}>{blocks(inner, depth + 1)}</blockquote>);
    } else if (line.includes("|") && TABLE_RULE_RE.test(lines[at + 1] ?? "")) {
      const [head = "", , ...rows] = take((x) => x.includes("|"));
      out.push(
        <div key={at} className="md-table-wrap">
          <table className="md-table">
            <thead>
              <tr>
                {splitCells(head).map((x, i) => (
                  <th key={i}>{inline(x)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, r) => (
                <tr key={r}>
                  {splitCells(row).map((x, i) => (
                    <td key={i}>{inline(x)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
    } else if (ITEM_RE.test(line)) {
      out.push(parseList());
    } else {
      const first = lines[at++] ?? "";
      const more = take(
        (x) => x.trim() !== "" && !/^\s*(`{3,}|~{3,}|#{1,6}\s|>)/.test(x) && !ITEM_RE.test(x),
      );
      out.push(<p key={at}>{inline([first, ...more].join("\n"))}</p>);
    }
  }

  return out;

  function parseList(): ReactNode {
    const [, indent = "", mark = ""] = ITEM_RE.exec(lines[at] ?? "") ?? [];
    const numbered = /\d/.test(mark);
    const items: ReactNode[] = [];
    while (at < lines.length) {
      const item = ITEM_RE.exec(lines[at] ?? "");
      if (!item || (item[1] ?? "").length !== indent.length || /\d/.test(item[2] ?? "") !== numbered) {
        break;
      }
      at++;
      const inner = [item[3] ?? ""];
      while (at < lines.length) {
        const next = lines[at] ?? "";
        const deeper = (/^\s*/.exec(next)?.[0].length ?? 0) > indent.length;
        const after = lines[at + 1] ?? "";
        if (
          next.trim()
            ? !deeper
            : !/^\s/.test(after) || (/^\s*/.exec(after)?.[0].length ?? 0) <= indent.length
        ) {
          break;
        }
        inner.push(next);
        at++;
      }
      const spaces = Math.min(
        ...inner
          .slice(1)
          .filter((x) => x.trim())
          .map((x) => /^\s*/.exec(x)?.[0].length ?? 0),
      );
      const [head = "", ...rest] = inner;
      items.push(
        <li key={at}>
          {inline(head)}
          {rest.length > 0 &&
            blocks(
              rest.map((x) => x.slice(Number.isFinite(spaces) ? spaces : 0)),
              depth + 1,
            )}
        </li>,
      );
      while (!(lines[at] ?? "x").trim() && ITEM_RE.test(lines[at + 1] ?? "")) at++;
    }
    const start = Number.parseInt(mark, 10);
    return numbered ? (
      <ol key={at} start={start}>
        {items}
      </ol>
    ) : (
      <ul key={at}>{items}</ul>
    );
  }
}

const INLINE_RE =
  /(`+)([\s\S]{0,2000}?[^`])\1(?!`)|\*\*([\s\S]{1,2000}?)\*\*|(?<![\w*])\*(?!\s)([^*\n]{1,2000}?)(?<!\s)\*(?![\w*])|~~([\s\S]{1,2000}?)~~|\[([^\]\n]{1,500})\]\(([^)\s]{1,2000})\)|(https?:\/\/[^\s<>)\]]*[^\s<>)\].,:;!?])/g;

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let from = 0;
  for (const match of text.matchAll(INLINE_RE)) {
    const [all, , code, bold, italic, gone, name, target, address] = match;
    const idx = match.index ?? 0;
    out.push(text.slice(from, idx));
    from = idx + all.length;
    if (code !== undefined) out.push(<code key={idx}>{code}</code>);
    else if (bold) out.push(<strong key={idx}>{inline(bold)}</strong>);
    else if (italic) out.push(<em key={idx}>{inline(italic)}</em>);
    else if (gone) out.push(<s key={idx}>{inline(gone)}</s>);
    else {
      const href = target ?? address ?? "";
      const shown = name ? inline(name) : href;
      out.push(
        /^https?:\/\//i.test(href) ? (
          <a key={idx} href={href} target="_blank" rel="noopener noreferrer" title={href}>
            {shown}
          </a>
        ) : (
          <Fragment key={idx}>{shown}</Fragment>
        ),
      );
    }
  }
  out.push(text.slice(from));
  return out;
}
