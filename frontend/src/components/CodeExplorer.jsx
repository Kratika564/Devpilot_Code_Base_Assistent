import { useEffect, useMemo, useRef, useState } from 'react'
import { fetchGitHubFileContent, fetchGitHubRepoTree } from '../services/api'
import { inferLanguageFromPath, tokenizeCodeLine } from '../utils/syntaxHighlight'

export default function CodeExplorer({
  repository,
  selectedFile,
  highlightedRange,
  citedFiles,
  onSelectFile,
}) {
  const [files, setFiles] = useState([])
  const [searchQuery, setSearchQuery] = useState('')
  const [loadingTree, setLoadingTree] = useState(true)
  const [treeError, setTreeError] = useState('')

  const [fileContent, setFileContent] = useState('')
  const [loadingFile, setLoadingFile] = useState(false)
  const [fileError, setFileError] = useState('')

  const highlightedLineRef = useRef(null)

  useEffect(() => {
    let active = true

    async function loadTree() {
      setLoadingTree(true)
      setTreeError('')
      try {
        const treeFiles = await fetchGitHubRepoTree(
          repository.owner,
          repository.name,
          repository.latest_commit_sha,
        )
        if (!active) return
        setFiles(treeFiles)
        if (treeFiles.length > 0) {
          onSelectFile((prev) => prev || treeFiles[0], null)
        }
      } catch (err) {
        if (!active) return
        setTreeError(err.message || 'Unable to load repository file list.')
      } finally {
        if (active) setLoadingTree(false)
      }
    }

    loadTree()
    return () => {
      active = false
    }
  }, [repository.owner, repository.name, repository.latest_commit_sha, onSelectFile])

  const mergedFiles = useMemo(() => {
    const unique = new Set([...files, ...citedFiles])
    return Array.from(unique).sort((a, b) => a.localeCompare(b))
  }, [files, citedFiles])

  const filteredFiles = useMemo(() => {
    const q = searchQuery.trim().toLowerCase()
    if (!q) return mergedFiles
    return mergedFiles.filter((filePath) => filePath.toLowerCase().includes(q))
  }, [mergedFiles, searchQuery])

  useEffect(() => {
    if (!selectedFile) return undefined
    let active = true

    async function loadFile() {
      setLoadingFile(true)
      setFileError('')
      try {
        const text = await fetchGitHubFileContent(
          repository.owner,
          repository.name,
          repository.latest_commit_sha,
          selectedFile,
        )
        if (active) setFileContent(text)
      } catch (err) {
        if (active) {
          setFileContent('')
          setFileError(err.message || 'Failed to load file contents.')
        }
      } finally {
        if (active) setLoadingFile(false)
      }
    }

    loadFile()
    return () => {
      active = false
    }
  }, [repository.owner, repository.name, repository.latest_commit_sha, selectedFile])

  useEffect(() => {
    if (!loadingFile && highlightedRange && highlightedLineRef.current) {
      highlightedLineRef.current.scrollIntoView({ behavior: 'smooth', block: 'center' })
    }
  }, [loadingFile, fileContent, highlightedRange])

  const lines = useMemo(() => {
    if (!fileContent) return []
    return fileContent.replace(/\r\n/g, '\n').split('\n')
  }, [fileContent])

  const language = inferLanguageFromPath(selectedFile)

  return (
    <div className="explorer-grid">
      <aside className="file-sidebar">
        <div className="field">
          <label htmlFor="file-filter">Files ({filteredFiles.length})</label>
          <input
            id="file-filter"
            type="search"
            className="input"
            placeholder="Filter file paths..."
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
        </div>

        {treeError && (
          <div className="alert alert-warning" style={{ fontSize: '0.8rem' }}>
            {treeError}
          </div>
        )}

        <div className="file-list">
          {loadingTree ? (
            <div className="page-subtitle" style={{ padding: 8 }}>
              Loading files...
            </div>
          ) : filteredFiles.length === 0 ? (
            <div className="page-subtitle" style={{ padding: 8 }}>
              No matching files found.
            </div>
          ) : (
            filteredFiles.map((filePath) => (
              <button
                key={filePath}
                type="button"
                className={`file-item ${selectedFile === filePath ? 'active' : ''}`}
                onClick={() => onSelectFile(filePath, null)}
              >
                {filePath}
              </button>
            ))
          )}
        </div>
      </aside>

      <div className="code-viewer">
        <div className="code-viewer-header">
          <div>
            <div className="mono" style={{ fontSize: '0.9rem', fontWeight: 600 }}>
              {selectedFile || 'Select a file'}
            </div>
          </div>
          <div className="repo-actions">
            {selectedFile && <span className="badge badge-neutral">{language}</span>}
            {highlightedRange && (
              <span className="badge badge-completed">
                Cited lines {highlightedRange.start}-{highlightedRange.end}
              </span>
            )}
          </div>
        </div>

        {loadingFile ? (
          <div className="empty-state">Loading file content...</div>
        ) : fileError ? (
          <div className="empty-state">
            <div className="alert alert-error" style={{ display: 'inline-block' }}>
              {fileError}
            </div>
          </div>
        ) : !selectedFile ? (
          <div className="empty-state">Choose a file from the left panel or click a chat citation.</div>
        ) : (
          <div className="code-scroll">
            {lines.map((lineText, index) => {
              const lineNumber = index + 1
              const isHighlighted =
                highlightedRange &&
                lineNumber >= highlightedRange.start &&
                lineNumber <= highlightedRange.end
              const isStartTarget =
                highlightedRange && lineNumber === highlightedRange.start
              const tokens = tokenizeCodeLine(lineText, language)

              return (
                <div
                  key={lineNumber}
                  ref={isStartTarget ? highlightedLineRef : null}
                  className={`code-line ${isHighlighted ? 'highlighted' : ''}`}
                >
                  <span className="line-num">{lineNumber}</span>
                  <span className="line-code">
                    {tokens.map((tok, tokIdx) => (
                      <span key={tokIdx} className={`tok-${tok.type}`}>
                        {tok.text}
                      </span>
                    ))}
                  </span>
                </div>
              )
            })}
          </div>
        )}
      </div>
    </div>
  )
}
