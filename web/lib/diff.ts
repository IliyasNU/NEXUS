/** A small reader for `git diff` output without renames, as src/nexus/git.py produces it. */

export interface DiffLine {
  kind: "hunk" | "same" | "plus" | "minus";
  old?: number;
  new?: number;
  text: string;
}

export interface FileDiff {
  path: string;
  binary: boolean;
  lines: DiffLine[];
}

/** Git quotes names with quotes, tabs or line breaks like C strings. */
const plain = (name: string) => (name.startsWith('"') ? (JSON.parse(name) as string) : name);

export function parseDiff(text: string): FileDiff[] {
  const files: FileDiff[] = [];
  let file: FileDiff | undefined;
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
        file?.lines.push({ kind: "plus", new: current++, text: content });
      } else if (sign === "-") {
        left--;
        file?.lines.push({ kind: "minus", old: old++, text: content });
      } else {
        left--;
        right--;
        file?.lines.push({ kind: "same", old: old++, new: current++, text: content });
      }
    } else if (line.startsWith("diff --git ")) {
      file = { path: "", binary: false, lines: [] };
      files.push(file);
    } else if (file && (line.startsWith("--- ") || line.startsWith("+++ "))) {
      const name = plain(line.slice(4).replace(/\t$/, ""));
      if (name !== "/dev/null") file.path = name.slice(2);
    } else if (file && line.startsWith("Binary files ")) {
      file.binary = true;
    } else if (file && line.startsWith("@@ ")) {
      const range = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@ ?(.*)$/.exec(line);
      if (!range) continue;
      old = Number(range[1]);
      left = Number(range[2] ?? 1);
      current = Number(range[3]);
      right = Number(range[4] ?? 1);
      file.lines.push({ kind: "hunk", text: range[5] ?? "" });
    }
  }
  return files;
}
