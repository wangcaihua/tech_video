/**
 * Lightweight, zero-dependency LaTeX-to-MathML converter for Chromium native math typesetting.
 *
 * Supports fractions (\frac), roots (\sqrt), big operators (\sum, \prod, \int, \lim) with limits,
 * subscripts/superscripts (_ / ^), grouped braces, \left/\right fences, matrices (\begin{bmatrix}),
 * \text / \mathrm / \mathbf / \mathbb, Greek letters, and common math operators/functions.
 */

const MAX_DEPTH = 32;

const SYMBOLS: Record<string, string> = {
  // Greek lowercase
  alpha: 'α', beta: 'β', gamma: 'γ', delta: 'δ', epsilon: 'ε', varepsilon: 'ε',
  zeta: 'ζ', eta: 'η', theta: 'θ', vartheta: 'ϑ', iota: 'ι', kappa: 'κ',
  lambda: 'λ', mu: 'μ', nu: 'ν', xi: 'ξ', pi: 'π', rho: 'ρ',
  sigma: 'σ', tau: 'τ', upsilon: 'υ', phi: 'φ', varphi: 'φ', chi: 'χ',
  psi: 'ψ', omega: 'ω',
  // Greek uppercase
  Gamma: 'Γ', Delta: 'Δ', Theta: 'Θ', Lambda: 'Λ', Xi: 'Ξ', Pi: 'Π',
  Sigma: 'Σ', Phi: 'Φ', Psi: 'Ψ', Omega: 'Ω',
  // Operators & relations
  cdot: '·', cdots: '⋯', ldots: '…', dots: '…', times: '×', div: '÷',
  pm: '±', mp: '∓', le: '≤', leq: '≤', ge: '≥', geq: '≥',
  ne: '≠', neq: '≠', approx: '≈', equiv: '≡', sim: '∼', propto: '∝',
  to: '→', rightarrow: '→', leftarrow: '←', Rightarrow: '⇒', Leftarrow: '⇐',
  leftrightarrow: '↔', Leftrightarrow: '⇔', mapsto: '↦',
  in: '∈', notin: '∉', subset: '⊂', subseteq: '⊆', supset: '⊃',
  cup: '∪', cap: '∩', emptyset: '∅', forall: '∀', exists: '∃',
  nabla: '∇', partial: '∂', infty: '∞', ell: 'ℓ',
  langle: '⟨', rangle: '⟩', lceil: '⌈', rceil: '⌉', lfloor: '⌊', rfloor: '⌋',
  quad: '\u2001', qquad: '\u2001\u2001', ',': '\u2009', ';': '\u2005', '!': '',
  '{': '{', '}': '}', '%': '%', '_': '_', '|': '‖',
};

const BIG_OPS: Record<string, string> = {
  sum: '∑',
  prod: '∏',
  int: '∫',
  iint: '∬',
  oint: '∮',
  lim: 'lim',
  bigcup: '⋃',
  bigcap: '⋂',
};

const FUNCTIONS = new Set([
  'sin', 'cos', 'tan', 'cot', 'sec', 'csc', 'arcsin', 'arccos', 'arctan',
  'sinh', 'cosh', 'tanh', 'log', 'ln', 'exp', 'max', 'min', 'sup', 'inf',
  'arg', 'det', 'dim', 'ker', 'deg', 'gcd', 'Pr', 'softmax', 'argmax', 'argmin',
]);

const BB_MAP: Record<string, string> = {
  R: 'ℝ', N: 'ℕ', Z: 'ℤ', Q: 'ℚ', C: 'ℂ', E: '𝔼', P: 'ℙ',
};

function escXml(s: string): string {
  return s
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

/** Splits `body` on top-level `\\` or `&` while skipping nested `\begin{...}...\end{...}` and `{...}`. */
function splitMatrixTopLevel(body: string, delimiter: '\\\\' | '&'): string[] {
  const parts: string[] = [];
  let envDepth = 0;
  let braceDepth = 0;
  let start = 0;
  let i = 0;

  while (i < body.length) {
    if (body.startsWith('\\begin{', i)) {
      envDepth++;
      const closeBrace = body.indexOf('}', i + 7);
      i = closeBrace >= 0 ? closeBrace + 1 : i + 7;
      continue;
    }
    if (body.startsWith('\\end{', i)) {
      envDepth = Math.max(0, envDepth - 1);
      const closeBrace = body.indexOf('}', i + 5);
      i = closeBrace >= 0 ? closeBrace + 1 : i + 5;
      continue;
    }
    if (body[i] === '\\') {
      if (delimiter === '\\\\' && envDepth === 0 && braceDepth === 0 && body[i + 1] === '\\') {
        parts.push(body.slice(start, i));
        i += 2;
        start = i;
        continue;
      }
      // Skip escaped character (e.g. \{, \}, \&)
      i += i + 1 < body.length ? 2 : 1;
      continue;
    }
    if (body[i] === '{') {
      braceDepth++;
      i++;
      continue;
    }
    if (body[i] === '}') {
      braceDepth = Math.max(0, braceDepth - 1);
      i++;
      continue;
    }
    if (delimiter === '&' && envDepth === 0 && braceDepth === 0 && body[i] === '&') {
      parts.push(body.slice(start, i));
      i++;
      start = i;
      continue;
    }
    i++;
  }
  parts.push(body.slice(start));
  return parts;
}

class LatexParser {
  private src: string;
  private pos = 0;
  private depth: number;

  constructor(src: string, depth = 0) {
    this.src = (typeof src === 'string' ? src : String(src ?? '')).trim();
    this.depth = depth;
  }

  private eof(): boolean {
    return this.pos >= this.src.length;
  }

  private peek(): string {
    return this.src[this.pos] ?? '';
  }

  private skipSpaces(): void {
    while (!this.eof() && /\s/.test(this.peek())) this.pos++;
  }

  private readCommand(): string {
    this.pos++; // skip '\'
    if (this.eof()) return '';
    const ch = this.peek();
    if (!/[A-Za-z]/.test(ch)) {
      this.pos++;
      return ch;
    }
    const start = this.pos;
    while (!this.eof() && /[A-Za-z]/.test(this.peek())) this.pos++;
    return this.src.slice(start, this.pos);
  }

  private readRawBrace(): string {
    this.skipSpaces();
    if (this.peek() !== '{') {
      if (this.eof()) return '';
      const ch = this.src[this.pos++];
      return ch;
    }
    this.pos++; // skip '{'
    let depth = 1;
    const start = this.pos;
    while (!this.eof() && depth > 0) {
      const c = this.src[this.pos++];
      if (c === '\\' && !this.eof()) {
        this.pos++;
        continue;
      }
      if (c === '{') depth++;
      else if (c === '}') depth--;
    }
    return this.src.slice(start, depth === 0 ? this.pos - 1 : this.pos);
  }

  private readArg(): string {
    this.skipSpaces();
    if (this.eof()) return '<mrow></mrow>';
    if (this.depth >= MAX_DEPTH) {
      const rest = this.src.slice(this.pos);
      this.pos = this.src.length;
      return `<mtext>${escXml(rest)}</mtext>`;
    }
    if (this.peek() === '{') {
      const inner = this.readRawBrace();
      return `<mrow>${new LatexParser(inner, this.depth + 1).parseAll()}</mrow>`;
    }
    this.depth++;
    try {
      return this.parseAtom().xml;
    } finally {
      this.depth--;
    }
  }

  private readOptionalBracket(): string | null {
    this.skipSpaces();
    if (this.peek() !== '[') return null;
    this.pos++;
    let depth = 1;
    const start = this.pos;
    while (!this.eof() && depth > 0) {
      const c = this.src[this.pos++];
      if (c === '\\' && !this.eof()) {
        this.pos++;
        continue;
      }
      if (c === '[') depth++;
      else if (c === ']') depth--;
    }
    const content = this.src.slice(start, depth === 0 ? this.pos - 1 : this.pos);
    return `<mrow>${new LatexParser(content, this.depth + 1).parseAll()}</mrow>`;
  }

  private parseMatrix(envName: string): string {
    const beginTag = `\\begin{${envName}}`;
    const endTag = `\\end{${envName}}`;
    let nest = 1;
    let cursor = this.pos;
    let endIdx = -1;

    while (cursor < this.src.length && nest > 0) {
      const nextBegin = this.src.indexOf(beginTag, cursor);
      const nextEnd = this.src.indexOf(endTag, cursor);
      if (nextEnd < 0) break;
      if (nextBegin >= 0 && nextBegin < nextEnd) {
        nest++;
        cursor = nextBegin + beginTag.length;
      } else {
        nest--;
        if (nest === 0) {
          endIdx = nextEnd;
        }
        cursor = nextEnd + endTag.length;
      }
    }

    const body = endIdx >= 0 ? this.src.slice(this.pos, endIdx) : this.src.slice(this.pos);
    this.pos = endIdx >= 0 ? endIdx + endTag.length : this.src.length;

    const rows = splitMatrixTopLevel(body, '\\\\')
      .map((r) => r.trim())
      .filter(Boolean);
    const mtrXml = rows
      .map((row) => {
        const cols = splitMatrixTopLevel(row, '&').map(
          (c) => `<mtd>${new LatexParser(c, this.depth + 1).parseAll()}</mtd>`,
        );
        return `<mtr>${cols.join('')}</mtr>`;
      })
      .join('');
    const fences: Record<string, [string, string]> = {
      bmatrix: ['[', ']'],
      pmatrix: ['(', ')'],
      vmatrix: ['|', '|'],
      Bmatrix: ['{', '}'],
      matrix: ['', ''],
    };
    const [open, close] = fences[envName] ?? ['[', ']'];
    const table = `<mtable>${mtrXml}</mtable>`;
    if (!open && !close) return table;
    return `<mrow><mo stretchy="true">${escXml(open)}</mo>${table}<mo stretchy="true">${escXml(close)}</mo></mrow>`;
  }

  private parseAtom(): {xml: string; isBigOp: boolean} {
    this.skipSpaces();
    if (this.eof()) return {xml: '', isBigOp: false};
    if (this.depth > MAX_DEPTH) {
      const rest = this.src.slice(this.pos);
      this.pos = this.src.length;
      return {xml: `<mtext>${escXml(rest)}</mtext>`, isBigOp: false};
    }
    const ch = this.peek();

    if (ch === '{') {
      const inner = this.readRawBrace();
      return {xml: `<mrow>${new LatexParser(inner, this.depth + 1).parseAll()}</mrow>`, isBigOp: false};
    }

    if (ch === '\\') {
      const cmd = this.readCommand();
      if (cmd === 'frac' || cmd === 'dfrac' || cmd === 'tfrac') {
        const num = this.readArg();
        const den = this.readArg();
        return {xml: `<mfrac>${num}${den}</mfrac>`, isBigOp: false};
      }
      if (cmd === 'sqrt') {
        const idx = this.readOptionalBracket();
        const body = this.readArg();
        return {xml: idx ? `<mroot>${body}${idx}</mroot>` : `<msqrt>${body}</msqrt>`, isBigOp: false};
      }
      if (cmd === 'text' || cmd === 'textrm' || cmd === 'operatorname') {
        const txt = this.readRawBrace();
        return {xml: `<mtext>${escXml(txt)}</mtext>`, isBigOp: false};
      }
      if (cmd === 'mathrm') {
        const txt = this.readRawBrace();
        return {xml: `<mi mathvariant="normal">${escXml(txt)}</mi>`, isBigOp: false};
      }
      if (cmd === 'mathbf' || cmd === 'boldsymbol') {
        const txt = this.readRawBrace();
        return {xml: `<mi mathvariant="bold">${escXml(txt)}</mi>`, isBigOp: false};
      }
      if (cmd === 'mathbb') {
        const txt = this.readRawBrace().trim();
        const mapped = txt.split('').map((c) => BB_MAP[c] ?? c).join('');
        return {xml: `<mi mathvariant="double-struck">${escXml(mapped)}</mi>`, isBigOp: false};
      }
      if (cmd === 'hat' || cmd === 'bar' || cmd === 'tilde' || cmd === 'vec') {
        const accentMap: Record<string, string> = {hat: '^', bar: '¯', tilde: '~', vec: '→'};
        const base = this.readArg();
        return {xml: `<mover accent="true">${base}<mo>${accentMap[cmd]}</mo></mover>`, isBigOp: false};
      }
      if (cmd === 'left' || cmd === 'right') {
        this.skipSpaces();
        if (this.eof()) return {xml: '', isBigOp: false};
        let delim = '';
        if (this.peek() === '\\') {
          const dcmd = this.readCommand();
          delim = SYMBOLS[dcmd] ?? dcmd;
        } else {
          delim = this.src[this.pos++];
        }
        if (delim === '.') return {xml: '', isBigOp: false};
        return {xml: `<mo stretchy="true">${escXml(delim)}</mo>`, isBigOp: false};
      }
      if (cmd === 'begin') {
        const env = this.readRawBrace().trim();
        return {xml: this.parseMatrix(env), isBigOp: false};
      }
      if (cmd in BIG_OPS) {
        return {xml: `<mo largeop="true" movablelimits="true">${escXml(BIG_OPS[cmd])}</mo>`, isBigOp: true};
      }
      if (FUNCTIONS.has(cmd)) {
        return {xml: `<mi mathvariant="normal">${escXml(cmd)}</mi>`, isBigOp: false};
      }
      if (cmd in SYMBOLS) {
        const sym = SYMBOLS[cmd];
        if (!sym) return {xml: '', isBigOp: false};
        return {xml: /^[α-ωΑ-Ωℓ]$/.test(sym) ? `<mi>${sym}</mi>` : `<mo>${escXml(sym)}</mo>`, isBigOp: false};
      }
      return {xml: `<mi>${escXml(cmd)}</mi>`, isBigOp: false};
    }

    if (/[0-9]/.test(ch)) {
      const start = this.pos;
      while (!this.eof() && /[0-9.]/.test(this.peek())) this.pos++;
      return {xml: `<mn>${escXml(this.src.slice(start, this.pos))}</mn>`, isBigOp: false};
    }

    if (/[A-Za-z]/.test(ch)) {
      this.pos++;
      return {xml: `<mi>${escXml(ch)}</mi>`, isBigOp: false};
    }

    this.pos++;
    return {xml: `<mo>${escXml(ch)}</mo>`, isBigOp: false};
  }

  private parseFactor(): string {
    const {xml: base, isBigOp} = this.parseAtom();
    if (!base) return '';
    let sub: string | null = null;
    let sup: string | null = null;

    while (true) {
      this.skipSpaces();
      if (this.peek() === '_' && sub === null) {
        this.pos++;
        sub = this.readArg();
      } else if (this.peek() === '^' && sup === null) {
        this.pos++;
        sup = this.readArg();
      } else {
        break;
      }
    }

    if (sub && sup) {
      return isBigOp ? `<munderover>${base}${sub}${sup}</munderover>` : `<msubsup>${base}${sub}${sup}</msubsup>`;
    }
    if (sub) {
      return isBigOp ? `<munder>${base}${sub}</munder>` : `<msub>${base}${sub}</msub>`;
    }
    if (sup) {
      return isBigOp ? `<mover>${base}${sup}</mover>` : `<msup>${base}${sup}</msup>`;
    }
    return base;
  }

  public parseAll(): string {
    if (this.depth > MAX_DEPTH) {
      return `<mtext>${escXml(this.src)}</mtext>`;
    }
    const out: string[] = [];
    while (!this.eof()) {
      this.skipSpaces();
      if (this.eof()) break;
      const node = this.parseFactor();
      if (node) out.push(node);
    }
    return out.join('');
  }
}

export function latexToMathML(latex: string, display: 'block' | 'inline' = 'block'): string {
  const safeDisplay: 'block' | 'inline' = display === 'inline' ? 'inline' : 'block';
  const inner = new LatexParser(latex, 0).parseAll();
  return `<math xmlns="http://www.w3.org/1998/Math/MathML" display="${safeDisplay}">${inner}</math>`;
}
