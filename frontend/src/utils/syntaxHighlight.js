const KEYWORDS = new Set([
  'async', 'await', 'break', 'case', 'catch', 'class', 'const', 'continue',
  'def', 'default', 'delete', 'do', 'elif', 'else', 'enum', 'export', 'extends',
  'false', 'finally', 'fn', 'for', 'from', 'fun', 'func', 'function', 'if',
  'impl', 'import', 'in', 'interface', 'let', 'match', 'namespace', 'new',
  'nil', 'none', 'None', 'null', 'package', 'private', 'protected', 'pub',
  'public', 'raise', 'return', 'self', 'static', 'struct', 'switch', 'this',
  'throw', 'throws', 'true', 'True', 'False', 'try', 'type', 'typedef',
  'using', 'val', 'var', 'void', 'while', 'with', 'yield',
])

const TOKEN_REGEX =
  /(\/\/.*$|#.*$|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\b\d+(?:\.\d+)?\b|\b[A-Za-z_][A-Za-z0-9_]*\b)/g

export function tokenizeCodeLine(line, language) {
  if (!line) return [{ type: 'plain', text: '' }]

  const trimmed = line.trimStart()
  if (
    trimmed.startsWith('//') ||
    trimmed.startsWith('#') ||
    trimmed.startsWith('/*') ||
    trimmed.startsWith('*')
  ) {
    if (language !== 'css' && language !== 'html') {
      return [{ type: 'comment', text: line }]
    }
    if (trimmed.startsWith('/*') || trimmed.startsWith('*')) {
      return [{ type: 'comment', text: line }]
    }
  }

  const tokens = []
  let lastIndex = 0

  for (const match of line.matchAll(TOKEN_REGEX)) {
    const idx = match.index ?? 0
    if (idx > lastIndex) {
      tokens.push({ type: 'plain', text: line.slice(lastIndex, idx) })
    }
    const word = match[0]
    let type = 'plain'
    if (word.startsWith('//') || (word.startsWith('#') && language !== 'css')) {
      type = 'comment'
    } else if (word.startsWith('"') || word.startsWith("'") || word.startsWith('`')) {
      type = 'string'
    } else if (/^\d/.test(word)) {
      type = 'number'
    } else if (KEYWORDS.has(word)) {
      type = 'keyword'
    } else if (/^[A-Z][A-Za-z0-9_]*$/.test(word)) {
      type = 'type'
    }
    tokens.push({ type, text: word })
    lastIndex = idx + word.length
  }

  if (lastIndex < line.length) {
    tokens.push({ type: 'plain', text: line.slice(lastIndex) })
  }

  return tokens
}

export function inferLanguageFromPath(filePath) {
  const ext = filePath?.split('.').pop()?.toLowerCase() || ''
  const map = {
    py: 'python',
    js: 'javascript',
    jsx: 'javascript',
    mjs: 'javascript',
    ts: 'typescript',
    tsx: 'typescript',
    java: 'java',
    c: 'c',
    h: 'c',
    cpp: 'cpp',
    hpp: 'cpp',
    cs: 'csharp',
    go: 'go',
    rs: 'rust',
    php: 'php',
    rb: 'ruby',
    swift: 'swift',
    kt: 'kotlin',
    html: 'html',
    css: 'css',
  }
  return map[ext] || 'text'
}
