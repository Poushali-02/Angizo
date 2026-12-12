import * as path from "path";
import { execFile } from "child_process";
import * as vscode from "vscode";

export interface SyntaxIssue {
  line: number; // 0-indexed
  column: number; // 0-indexed
  message: string;
}

const OPEN_TO_CLOSE: Record<string, string> = { "(": ")", "[": "]", "{": "}" };
const CLOSE_TO_OPEN: Record<string, string> = { ")": "(", "]": "[", "}": "{" };

/**
 * Universal structural checker for unmatched/mismatched brackets ({}, [], ())
 * and unclosed quotes. Works for any language with zero dependencies.
 */
export function checkBracketsAndQuotes(text: string): SyntaxIssue[] {
  const issues: SyntaxIssue[] = [];
  const stack: Array<{ ch: string; line: number; col: number }> = [];
  const lines = text.split(/\r?\n/);

  let tripleQuote: string | null = null; // '"""' or "'''"

  for (let lineIdx = 0; lineIdx < lines.length; lineIdx++) {
    const line = lines[lineIdx];
    let inString: string | null = null;

    for (let i = 0; i < line.length; i++) {
      const ch = line[i];

      if (tripleQuote) {
        if (line.startsWith(tripleQuote, i)) {
          tripleQuote = null;
          i += 2;
        }
        continue;
      }

      if (inString) {
        if (ch === "\\") {
          i++; // skip escaped character
          continue;
        }
        if (ch === inString) {
          inString = null;
        }
        continue;
      }

      // Line comments (# or //)
      if (ch === "#" || (ch === "/" && line[i + 1] === "/")) {
        break;
      }

      // Triple-quoted strings (Python)
      if (line.startsWith('"""', i) || line.startsWith("'''", i)) {
        tripleQuote = line.slice(i, i + 3);
        i += 2;
        continue;
      }

      if (ch === '"' || ch === "'") {
        inString = ch;
        continue;
      }

      if (OPEN_TO_CLOSE[ch]) {
        stack.push({ ch, line: lineIdx, col: i });
      } else if (CLOSE_TO_OPEN[ch]) {
        const expectedOpen = CLOSE_TO_OPEN[ch];
        if (stack.length === 0) {
          issues.push({ line: lineIdx, column: i, message: `Unexpected closing '${ch}'` });
        } else if (stack[stack.length - 1].ch !== expectedOpen) {
          const top = stack[stack.length - 1];
          issues.push({
            line: lineIdx,
            column: i,
            message: `Mismatched '${ch}', expected '${OPEN_TO_CLOSE[top.ch]}'`,
          });
        } else {
          stack.pop();
        }
      }
    }

    if (inString) {
      issues.push({ line: lineIdx, column: Math.max(0, line.length - 1), message: "Unclosed string literal" });
    }
  }

  for (const unclosed of stack) {
    issues.push({ line: unclosed.line, column: unclosed.col, message: `Unclosed '${unclosed.ch}'` });
  }

  return issues;
}

function execStdin(cmd: string, args: string[], input: string): Promise<{ code: number; stderr: string }> {
  return new Promise((resolve) => {
    const child = execFile(cmd, args, { timeout: 2000, windowsHide: true }, (err, _stdout, stderr) => {
      if (!err) {
        resolve({ code: 0, stderr: "" });
        return;
      }
      if ((err as NodeJS.ErrnoException).code === "ENOENT") {
        resolve({ code: -1, stderr: "" });
        return;
      }
      resolve({ code: 1, stderr: stderr || err.message || "" });
    });
    child.stdin?.end(input);
  });
}

async function checkPython(text: string): Promise<SyntaxIssue[]> {
  const script =
    "import ast, sys, json\n" +
    "try:\n" +
    "    ast.parse(sys.stdin.read())\n" +
    "except SyntaxError as e:\n" +
    "    print(json.dumps({'line': max(0, (e.lineno or 1) - 1), 'col': max(0, (e.offset or 1) - 1), 'msg': e.msg}), file=sys.stderr)\n" +
    "    sys.exit(1)\n";

  for (const py of ["python", "python3"]) {
    const res = await execStdin(py, ["-c", script], text);
    if (res.code === -1) continue; // binary not installed
    if (res.code === 0) return [];
    const lastLine = res.stderr.trim().split(/\r?\n/).pop() || "";
    try {
      const parsed = JSON.parse(lastLine);
      return [{ line: parsed.line ?? 0, column: parsed.col ?? 0, message: parsed.msg || "Syntax error" }];
    } catch {
      return [{ line: 0, column: 0, message: "Python syntax error" }];
    }
  }
  return [];
}

async function checkJavaScript(text: string): Promise<SyntaxIssue[]> {
  const script =
    "const vm = require('vm'), fs = require('fs');\n" +
    "try { new vm.Script(fs.readFileSync(0, 'utf8')); } catch (e) {\n" +
    "  const m = (e.stack || '').match(/:(\\d+)/);\n" +
    "  const line = m ? Math.max(0, parseInt(m[1], 10) - 1) : 0;\n" +
    "  process.stderr.write(JSON.stringify({ line, msg: e.message }));\n" +
    "  process.exit(1);\n" +
    "}\n";
  const res = await execStdin("node", ["-e", script], text);
  if (res.code <= 0) return [];
  try {
    const parsed = JSON.parse(res.stderr.trim());
    return [{ line: parsed.line ?? 0, column: 0, message: parsed.msg || "Syntax error" }];
  } catch {
    return [{ line: 0, column: 0, message: "JavaScript syntax error" }];
  }
}

function checkJson(text: string): SyntaxIssue[] {
  try {
    JSON.parse(text);
    return [];
  } catch (e) {
    const msg = e instanceof Error ? e.message : "Invalid JSON";
    const match = msg.match(/line\s+(\d+)/i);
    const line = match ? Math.max(0, parseInt(match[1], 10) - 1) : 0;
    return [{ line, column: 0, message: msg }];
  }
}

type RuntimeChecker = (text: string) => Promise<SyntaxIssue[]> | SyntaxIssue[];

const RUNTIME_CHECKERS: Record<string, RuntimeChecker> = {
  ".py": checkPython,
  ".js": checkJavaScript,
  ".mjs": checkJavaScript,
  ".cjs": checkJavaScript,
  ".json": checkJson,
};

/**
 * Generalized fallback syntax check when VS Code has no active LSP diagnostics.
 * Runs a runtime syntax checker if available for the extension, otherwise falls
 * back to the universal bracket/quote structural checker.
 */
export async function checkFallbackSyntax(doc: vscode.TextDocument): Promise<vscode.Diagnostic[]> {
  const text = doc.getText();
  if (!text.trim()) return [];

  const ext = path.extname(doc.fileName || "").toLowerCase();
  const runtimeChecker = RUNTIME_CHECKERS[ext];

  let issues: SyntaxIssue[] = [];
  if (runtimeChecker) {
    issues = await runtimeChecker(text);
  } else {
    issues = checkBracketsAndQuotes(text);
  }

  return issues.map((issue) => {
    const line = Math.min(Math.max(0, issue.line), Math.max(0, doc.lineCount - 1));
    const col = Math.max(0, issue.column);
    const range = new vscode.Range(line, col, line, col + 1);
    const diag = new vscode.Diagnostic(range, issue.message, vscode.DiagnosticSeverity.Error);
    diag.source = "angizo-fallback";
    return diag;
  });
}
