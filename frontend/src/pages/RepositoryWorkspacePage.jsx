import { useCallback, useEffect, useMemo, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import ChatHistory from '../components/ChatHistory'
import CodeExplorer from '../components/CodeExplorer'
import CodebaseChat from '../components/CodebaseChat'
import RepositorySettings from '../components/RepositorySettings'
import { useAuth } from '../context/AuthContext'
import {
  deleteRepository,
  getConversationMessages,
  getRepository,
  indexRepository,
} from '../services/api'

export default function RepositoryWorkspacePage() {
  const { repositoryId } = useParams()
  const { token } = useAuth()
  const navigate = useNavigate()

  const [repository, setRepository] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [activeTab, setActiveTab] = useState('chat')

  // Chat state
  const [conversationId, setConversationId] = useState(null)
  const [messages, setMessages] = useState([])
  const [loadingHistoryMessages, setLoadingHistoryMessages] = useState(false)

  // Explorer state
  const [selectedFile, setSelectedFile] = useState('')
  const [highlightedRange, setHighlightedRange] = useState(null)

  // Management state
  const [reindexing, setReindexing] = useState(false)
  const [reindexSummary, setReindexSummary] = useState(null)
  const [reindexError, setReindexError] = useState('')
  const [deleting, setDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState('')

  const loadRepo = useCallback(
    async ({ silent = false } = {}) => {
      if (!silent) setLoading(true)
      try {
        const data = await getRepository(repositoryId, token)
        setRepository(data)
        setError('')
      } catch (err) {
        if (!silent) setError(err.message || 'Failed to load repository.')
      } finally {
        if (!silent) setLoading(false)
      }
    },
    [repositoryId, token],
  )

  useEffect(() => {
    setConversationId(null)
    setMessages([])
    setSelectedFile('')
    setHighlightedRange(null)
    setReindexSummary(null)
    setReindexError('')
    loadRepo()
  }, [loadRepo])

  useEffect(() => {
    if (
      !repository ||
      (repository.indexing_status !== 'pending' && repository.indexing_status !== 'indexing')
    ) {
      return undefined
    }
    const timer = setInterval(() => {
      loadRepo({ silent: true })
    }, 1500)
    return () => clearInterval(timer)
  }, [repository, loadRepo])

  const citedFiles = useMemo(() => {
    const paths = new Set()
    for (const msg of messages) {
      for (const cit of msg.citations || []) {
        if (cit.file_path) paths.add(cit.file_path)
      }
    }
    return Array.from(paths)
  }, [messages])

  const handleSelectCitation = (citation) => {
    setSelectedFile(citation.file_path)
    setHighlightedRange({ start: citation.start_line, end: citation.end_line })
    setActiveTab('explorer')
  }

  const handleSelectFile = useCallback((filePathOrUpdater, range) => {
    if (typeof filePathOrUpdater === 'function') {
      setSelectedFile((prev) => filePathOrUpdater(prev))
    } else {
      setSelectedFile(filePathOrUpdater)
    }
    setHighlightedRange(range)
  }, [])

  const handleOpenConversation = async (convId) => {
    setLoadingHistoryMessages(true)
    try {
      const historyMessages = await getConversationMessages(convId, token)
      setConversationId(convId)
      setMessages(
        historyMessages.map((msg) => ({
          id: msg.id,
          role: msg.role,
          content: msg.content,
          citations: [],
        })),
      )
      setActiveTab('chat')
    } catch (err) {
      setError(err.message || 'Failed to load conversation messages.')
    } finally {
      setLoadingHistoryMessages(false)
    }
  }

  const handleNewConversation = () => {
    setConversationId(null)
    setMessages([])
    setActiveTab('chat')
  }

  const handleReindex = async () => {
    setReindexing(true)
    setReindexError('')
    setReindexSummary(null)
    try {
      const summary = await indexRepository(repositoryId, token)
      setReindexSummary(summary)
      await loadRepo({ silent: true })
    } catch (err) {
      setReindexError(err.message || 'Re-indexing failed.')
      await loadRepo({ silent: true })
    } finally {
      setReindexing(false)
    }
  }

  const handleDelete = async () => {
    setDeleting(true)
    setDeleteError('')
    try {
      await deleteRepository(repositoryId, token)
      navigate('/', { replace: true })
    } catch (err) {
      setDeleteError(err.message || 'Failed to delete repository.')
      setDeleting(false)
    }
  }

  if (loading) {
    return <div className="card empty-state">Loading repository workspace...</div>
  }

  if (error || !repository) {
    return (
      <div className="card">
        <div className="alert alert-error" role="alert" style={{ marginBottom: 16 }}>
          {error || 'Repository not found.'}
        </div>
        <Link to="/" className="btn btn-secondary">
          Back to Dashboard
        </Link>
      </div>
    )
  }

  const badgeClass =
    repository.indexing_status === 'completed' || repository.indexing_status === 'indexed'
      ? 'badge badge-completed'
      : repository.indexing_status === 'failed'
        ? 'badge badge-failed'
        : 'badge badge-pending'

  return (
    <section>
      <div className="workspace-header">
        <div>
          <div className="repo-owner">{repository.owner}</div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
            <h1 className="page-title">{repository.name}</h1>
            <span className={badgeClass}>{repository.indexing_status}</span>
            {repository.indexing_progress && (
              <span className="page-subtitle" style={{ margin: 0, color: 'var(--accent)' }}>
                {repository.indexing_progress}
              </span>
            )}
          </div>
        </div>

        <div className="repo-actions">
          <a
            href={repository.github_url}
            target="_blank"
            rel="noreferrer"
            className="btn btn-secondary btn-sm"
          >
            View on GitHub
          </a>
          <Link to="/" className="btn btn-secondary btn-sm">
            All Repositories
          </Link>
        </div>
      </div>

      <div className="tab-bar" role="tablist">
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'chat'}
          className={`tab-btn ${activeTab === 'chat' ? 'active' : ''}`}
          onClick={() => setActiveTab('chat')}
        >
          Codebase Chat
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'explorer'}
          className={`tab-btn ${activeTab === 'explorer' ? 'active' : ''}`}
          onClick={() => setActiveTab('explorer')}
        >
          Code Explorer
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'history'}
          className={`tab-btn ${activeTab === 'history' ? 'active' : ''}`}
          onClick={() => setActiveTab('history')}
        >
          Chat History
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={activeTab === 'settings'}
          className={`tab-btn ${activeTab === 'settings' ? 'active' : ''}`}
          onClick={() => setActiveTab('settings')}
        >
          Repository Management
        </button>
      </div>

      {loadingHistoryMessages ? (
        <div className="card empty-state">Loading conversation messages...</div>
      ) : activeTab === 'chat' ? (
        <CodebaseChat
          repository={repository}
          conversationId={conversationId}
          messages={messages}
          setMessages={setMessages}
          onConversationCreated={(id) => setConversationId(id)}
          onSelectCitation={handleSelectCitation}
          onNewConversation={handleNewConversation}
          onReindexClick={handleReindex}
          reindexing={reindexing}
        />
      ) : activeTab === 'explorer' ? (
        <CodeExplorer
          repository={repository}
          selectedFile={selectedFile}
          highlightedRange={highlightedRange}
          citedFiles={citedFiles}
          onSelectFile={handleSelectFile}
        />
      ) : activeTab === 'history' ? (
        <ChatHistory
          repositoryId={repository.id}
          activeConversationId={conversationId}
          onOpenConversation={handleOpenConversation}
          onNewConversation={handleNewConversation}
        />
      ) : (
        <RepositorySettings
          repository={repository}
          onReindex={handleReindex}
          reindexing={reindexing}
          reindexSummary={reindexSummary}
          reindexError={reindexError}
          onDelete={handleDelete}
          deleting={deleting}
          deleteError={deleteError}
        />
      )}
    </section>
  )
}
