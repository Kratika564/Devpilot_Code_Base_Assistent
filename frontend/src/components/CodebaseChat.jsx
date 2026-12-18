import { useEffect, useRef, useState } from 'react'
import { useAuth } from '../context/AuthContext'
import { getProviders, streamAskQuestion } from '../services/api'

export default function CodebaseChat({
  repository,
  conversationId,
  messages,
  setMessages,
  onConversationCreated,
  onSelectCitation,
  onNewConversation,
  onReindexClick,
  reindexing,
}) {
  const { token } = useAuth()
  const [providers, setProviders] = useState([])
  const [selectedProvider, setSelectedProvider] = useState('')
  const [selectedModel, setSelectedModel] = useState('')
  const [question, setQuestion] = useState('')
  const [streaming, setStreaming] = useState(false)
  const [error, setError] = useState('')
  const [loadingProviders, setLoadingProviders] = useState(true)

  const abortRef = useRef(null)
  const messagesEndRef = useRef(null)

  useEffect(() => {
    let active = true
    setLoadingProviders(true)
    getProviders(token)
      .then((list) => {
        if (!active || !Array.isArray(list) || list.length === 0) return
        setProviders(list)
        setSelectedProvider((prev) => prev || list[0].name)
        setSelectedModel((prev) => prev || list[0].default_model)
      })
      .catch((err) => {
        if (active) setError(err.message || 'Unable to load LLM providers.')
      })
      .finally(() => {
        if (active) setLoadingProviders(false)
      })

    return () => {
      active = false
    }
  }, [token])

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [messages])

  useEffect(() => {
    return () => {
      abortRef.current?.abort()
    }
  }, [])

  const activeProviderObj = providers.find((p) => p.name === selectedProvider)
  const modelOptions = activeProviderObj?.models || []

  const handleProviderChange = (nextProvider) => {
    setSelectedProvider(nextProvider)
    const found = providers.find((p) => p.name === nextProvider)
    setSelectedModel(found?.default_model || found?.models?.[0] || '')
  }

  const handleCancelStream = () => {
    abortRef.current?.abort()
  }

  const handleSubmit = async (event) => {
    event.preventDefault()
    if (streaming) return

    const trimmed = question.trim()
    if (!trimmed) {
      setError('Please enter a question about the repository.')
      return
    }

    setError('')
    setQuestion('')
    setStreaming(true)

    const userMsgId = `user-${Date.now()}`
    const assistantMsgId = `assistant-${Date.now()}`

    setMessages((prev) => [
      ...prev,
      { id: userMsgId, role: 'user', content: trimmed },
      {
        id: assistantMsgId,
        role: 'assistant',
        content: '',
        citations: [],
        streaming: true,
      },
    ])

    const controller = new AbortController()
    abortRef.current = controller
    let streamErrorMessage = ''

    try {
      await streamAskQuestion({
        repositoryId: repository.id,
        token,
        question: trimmed,
        provider: selectedProvider || null,
        model: selectedModel || null,
        conversationId,
        signal: controller.signal,
        onChunk: (delta) => {
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId ? { ...m, content: `${m.content}${delta}` } : m,
            ),
          )
        },
        onDone: (payload) => {
          if (payload?.conversation_id) {
            onConversationCreated(payload.conversation_id)
          }
          setMessages((prev) =>
            prev.map((m) =>
              m.id === assistantMsgId
                ? {
                    ...m,
                    content: payload?.answer ?? m.content,
                    citations: payload?.citations || [],
                    foundRelevantContext: payload?.found_relevant_context,
                    provider: payload?.provider,
                    model: payload?.model,
                    streaming: false,
                  }
                : m,
            ),
          )
        },
        onError: (errPayload) => {
          streamErrorMessage = errPayload?.detail || 'Streaming generation failed.'
        },
      })

      if (streamErrorMessage) {
        setError(streamErrorMessage)
        setMessages((prev) => prev.filter((m) => m.id !== assistantMsgId))
      }
    } catch (err) {
      if (err.name === 'AbortError') {
        setMessages((prev) =>
          prev.map((m) =>
            m.id === assistantMsgId
              ? {
                  ...m,
                  content: m.content
                    ? `${m.content}\n\n[Generation cancelled — incomplete response not saved]`
                    : '[Generation cancelled]',
                  streaming: false,
                }
              : m,
          ),
        )
      } else {
        setError(err.message || 'Failed to stream response.')
        setMessages((prev) => prev.filter((m) => m.id !== assistantMsgId))
      }
    } finally {
      abortRef.current = null
      setStreaming(false)
    }
  }

  return (
    <div className="chat-panel">
      {repository.indexing_status !== 'completed' &&
        repository.indexing_status !== 'indexed' && (
          <div className="alert alert-warning" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
            <span>
              Repository status is <strong>{repository.indexing_status}</strong>. Index the
              repository before asking questions so semantic search can find code chunks.
            </span>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={onReindexClick}
              disabled={reindexing}
            >
              {reindexing ? 'Indexing...' : 'Index Now'}
            </button>
          </div>
        )}

      <div className="chat-controls">
        <div className="chat-control-group">
          <label htmlFor="provider-select">LLM Provider</label>
          <select
            id="provider-select"
            className="select"
            value={selectedProvider}
            onChange={(e) => handleProviderChange(e.target.value)}
            disabled={loadingProviders || streaming}
          >
            {providers.map((p) => (
              <option key={p.name} value={p.name}>
                {p.name}
              </option>
            ))}
          </select>
        </div>

        <div className="chat-control-group" style={{ minWidth: 220 }}>
          <label htmlFor="model-select">Model</label>
          <select
            id="model-select"
            className="select"
            value={selectedModel}
            onChange={(e) => setSelectedModel(e.target.value)}
            disabled={loadingProviders || streaming}
          >
            {modelOptions.map((modelName) => (
              <option key={modelName} value={modelName}>
                {modelName}
              </option>
            ))}
          </select>
        </div>

        <div style={{ marginLeft: 'auto' }}>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={onNewConversation}
            disabled={streaming}
          >
            + New Chat
          </button>
        </div>
      </div>

      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}

      <div className="chat-messages">
        {messages.length === 0 ? (
          <div className="empty-state">
            <h3 style={{ marginTop: 0 }}>Ask about {repository.owner}/{repository.name}</h3>
            <p style={{ maxWidth: 480, margin: '8px auto 0' }}>
              Ask how functions work, where authentication or routing lives, or request
              explanations backed by file and line citations.
            </p>
          </div>
        ) : (
          messages.map((msg) => (
            <div key={msg.id} className={`chat-bubble ${msg.role}`}>
              <div className="chat-role">
                {msg.role === 'user'
                  ? 'You'
                  : `DevPilot${msg.model ? ` (${msg.provider || selectedProvider} · ${msg.model})` : ''}`}
              </div>
              <div className="chat-content">
                {msg.content}
                {msg.streaming && <span className="streaming-cursor" aria-hidden="true" />}
              </div>

              {Array.isArray(msg.citations) && msg.citations.length > 0 && (
                <div className="citations-list">
                  {msg.citations.map((cit, idx) => (
                    <button
                      key={`${cit.file_path}-${cit.start_line}-${idx}`}
                      type="button"
                      className="citation-chip"
                      title={`Open ${cit.file_path} lines ${cit.start_line}-${cit.end_line}`}
                      onClick={() => onSelectCitation(cit)}
                    >
                      <span>
                        {cit.file_path}:{cit.start_line}-{cit.end_line}
                      </span>
                      {typeof cit.similarity === 'number' && (
                        <span style={{ color: 'var(--text-muted)' }}>
                          {Math.round(cit.similarity * 100)}%
                        </span>
                      )}
                    </button>
                  ))}
                </div>
              )}
            </div>
          ))
        )}
        <div ref={messagesEndRef} />
      </div>

      <form className="chat-form" onSubmit={handleSubmit}>
        <textarea
          className="textarea"
          placeholder={`Ask a question about ${repository.name}...`}
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault()
              handleSubmit(e)
            }
          }}
          disabled={streaming}
        />

        <div className="chat-form-actions">
          <span className="page-subtitle" style={{ fontSize: '0.8rem', margin: 0 }}>
            {conversationId
              ? `Conversation: ${conversationId.slice(0, 8)}...`
              : 'New conversation will be created automatically'}
          </span>

          <div className="repo-actions">
            {streaming && (
              <button
                type="button"
                className="btn btn-danger btn-sm"
                onClick={handleCancelStream}
              >
                Stop Generating
              </button>
            )}
            <button type="submit" className="btn btn-primary" disabled={streaming}>
              {streaming ? 'Streaming...' : 'Send Question'}
            </button>
          </div>
        </div>
      </form>
    </div>
  )
}
