/** A small reader for the diff of one file, as `git diff` writes it. */

export interface DiffLine {
  kind: "hunk" | "same" | "plus" | "minus";
  old?: number;
  new?: number;
  text: string;
}

export interface FileDiff {
  binary: boolean;
  /** Before and after, if somebody made the file executable or the other way round. */
  modes: string[];
  lines: DiffLine[];
}

export function readDiff(text: string): FileDiff {
  const lines: DiffLine[] = [];
  const modes: string[] = [];
  let binary = false;
  let left = 0; // lines of the current hunk that are still to come
  let right = 0;
  let old = 0;
  let current = 0;
  for (const line of text.split("\n")) {
    if (left > 0 || right > 0) {
      const sign = line[0];
      const content = line.slice(1);
      if (sign === "\\") continue; // "\ No newline at end of file"
      if (sign === "+") {
        right--;
        lines.push({ kind: "plus", new: current++, text: content });
      } else if (sign === "-") {
        left--;
        lines.push({ kind: "minus", old: old++, text: content });
      } else {
        left--;
        right--;
        lines.push({ kind: "same", old: old++, new: current++, text: content });
      }
      continue;
    }
    const range = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$/.exec(line);
    const mode = /^(?:old|new) mode (\d+)$/.exec(line);
    if (range) {
      old = Number(range[1]);
      left = Number(range[2] ?? 1);
      current = Number(range[3]);
      right = Number(range[4] ?? 1);
      lines.push({ kind: "hunk", text: range[5] ?? "" });
    } else if (mode) {
      modes.push(mode[1] as string);
    } else if (line.startsWith("Binary files ")) {
      binary = true;
    }
  }
  return { binary, modes, lines };
}
