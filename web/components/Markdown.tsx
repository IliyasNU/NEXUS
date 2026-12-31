import { Fragment, type ReactNode } from "react";
import css from "./markdown.module.css";
import { CopyButton } from "./ui";

/** What agents write in conversations. Everything becomes React text, so an answer cannot bring its own HTML. */
export function Markdown({ text }: { text: string }) {
  return <div className={css.text}>{blocks(text.replace(/\r/g, "").split("\n"))}</div>;
}

/** Deeper than anybody writes. Without an end, a page could be brought down by an answer full of ">". */
const DEEPEST = 12;
const ITEM = /^(\s*)([-*+]|\d{1,9}[.)])\s+(.*)$/;
const RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const cells = (row: string) => row.trim().replace(/^\||\|$/g, "").split(/(?<!\\)\|/).map((x) => x.trim().replace(/\\\|/g, "|"));

function blocks(lines: string[], depth = 0): ReactNode[] {
  if (depth > DEEPEST) return [lines.join("\n")];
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
      at++;
      const code = take((x) => !x.trim().startsWith(fence[1] ?? "```")).join("\n");
      at++;
      out.push(
        <figure key={at} className={css.code}>
          <CopyButton text={code} small />
          <pre>{code}</pre>
        </figure>,
      );
    } else if (heading) {
      at++;
      out.push(<h3 key={at}>{inline(heading[2] ?? "")}</h3>);
    } else if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) {
      at++;
      out.push(<hr key={at} />);
    } else if (/^\s{0,3}>/.test(line)) {
      const inner = take((x) => /^\s{0,3}>/.test(x)).map((x) => x.replace(/^\s{0,3}>\s?/, ""));
      out.push(<blockquote key={at}>{blocks(inner, depth + 1)}</blockquote>);
    } else if (line.includes("|") && RULE.test(lines[at + 1] ?? "")) {
      const [head = "", , ...rows] = take((x) => x.includes("|"));
      out.push(
        <div key={at} className="scroll">
          <table className="table">
            <thead>
              <tr>
                {cells(head).map((x, i) => (
                  <th key={i}>{inline(x)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, r) => (
                <tr key={r}>
                  {cells(row).map((x, i) => (
                    <td key={i}>{inline(x)}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>,
      );
    } else if (ITEM.test(line)) {
      out.push(list());
    } else {
      // At least one line, or a line that only looks like the start of something would never end.
      const first = lines[at++] ?? "";
      const more = take((x) => x.trim() !== "" && !/^\s*(`{3,}|~{3,}|#{1,6}\s|>)/.test(x) && !ITEM.test(x));
      out.push(<p key={at}>{inline([first, ...more].join("\n"))}</p>);
    }
  }
  return out;

  function list(): ReactNode {
    const [, indent = "", mark = ""] = ITEM.exec(lines[at] ?? "") ?? [];
    const numbered = /\d/.test(mark);
    const items: ReactNode[] = [];
    while (at < lines.length) {
      const item = ITEM.exec(lines[at] ?? "");
      if (!item || (item[1] ?? "").length !== indent.length || /\d/.test(item[2] ?? "") !== numbered) break;
      at++;
      const inner = [item[3] ?? ""];
      // What is indented further belongs to this item, also after an empty line.
      while (at < lines.length) {
        const next = lines[at] ?? "";
        const deeper = (/^\s*/.exec(next)?.[0].length ?? 0) > indent.length;
        const after = lines[at + 1] ?? "";
        if (next.trim() ? !deeper : !/^\s/.test(after) || (/^\s*/.exec(after)?.[0].length ?? 0) <= indent.length) break;
        inner.push(next);
        at++;
      }
      const spaces = Math.min(...inner.slice(1).filter((x) => x.trim()).map((x) => /^\s*/.exec(x)?.[0].length ?? 0));
      const [head = "", ...rest] = inner;
      items.push(
        <li key={at}>
          {inline(head)}
          {rest.length > 0 && blocks(rest.map((x) => x.slice(Number.isFinite(spaces) ? spaces : 0)), depth + 1)}
        </li>,
      );
      while (!(lines[at] ?? "x").trim() && ITEM.test(lines[at + 1] ?? "")) at++;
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

const INLINE = /(`+)([\s\S]{0,2000}?[^`])\1(?!`)|\*\*([\s\S]{1,2000}?)\*\*|(?<![\w*])\*(?!\s)([^*\n]{1,2000}?)(?<!\s)\*(?![\w*])|~~([\s\S]{1,2000}?)~~|\[([^\]\n]{1,500})\]\(([^)\s]{1,2000})\)|(https?:\/\/[^\s<>)\]]*[^\s<>)\].,:;!?])/g;

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  let from = 0;
  for (const match of text.matchAll(INLINE)) {
    const [all, , code, bold, italic, gone, name, target, address] = match;
    out.push(text.slice(from, match.index));
    from = match.index + all.length;
    const key = match.index;
    if (code !== undefined) out.push(<code key={key}>{code}</code>);
    else if (bold) out.push(<strong key={key}>{inline(bold)}</strong>);
    else if (italic) out.push(<em key={key}>{inline(italic)}</em>);
    else if (gone) out.push(<s key={key}>{inline(gone)}</s>);
    else {
      const href = target ?? address ?? "";
      const shown = name ? inline(name) : href;
      // Files of the project are no addresses here, and anything else than a web page has no business in an answer.
      out.push(
        /^https?:\/\//i.test(href) ? (
          <a key={key} href={href} target="_blank" rel="noopener noreferrer" title={href}>
            {shown}
          </a>
        ) : (
          <Fragment key={key}>{shown}</Fragment>
        ),
      );
    }
  }
  out.push(text.slice(from));
  return out;
}
