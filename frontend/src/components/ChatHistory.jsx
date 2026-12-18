import { useEffect, useState } from 'react'
import { useAuth } from '../context/AuthContext'
import { getConversations } from '../services/api'

export default function ChatHistory({
  repositoryId,
  activeConversationId,
  onOpenConversation,
  onNewConversation,
}) {
  const { token } = useAuth()
  const [conversations, setConversations] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    setLoading(true)
    getConversations(repositoryId, token)
      .then((items) => {
        if (active) {
          setConversations(items)
          setError('')
        }
      })
      .catch((err) => {
        if (active) setError(err.message || 'Failed to load chat history.')
      })
      .finally(() => {
        if (active) setLoading(false)
      })

    return () => {
      active = false
    }
  }, [repositoryId, token])

  return (
    <div className="card">
      <div className="page-header" style={{ marginBottom: 16 }}>
        <div>
          <h2 style={{ margin: 0, fontSize: '1.15rem' }}>Previous Conversations</h2>
          <p className="page-subtitle">
            Reopen an earlier conversation to review messages or ask follow-up questions.
          </p>
        </div>
        <button type="button" className="btn btn-primary btn-sm" onClick={onNewConversation}>
          + New Conversation
        </button>
      </div>

      {error && (
        <div className="alert alert-error" role="alert" style={{ marginBottom: 14 }}>
          {error}
        </div>
      )}

      {loading ? (
        <div className="empty-state">Loading conversations...</div>
      ) : conversations.length === 0 ? (
        <div className="empty-state">
          No conversations yet for this repository. Start by asking a question in Codebase Chat.
        </div>
      ) : (
        <div className="history-list">
          {conversations.map((conv) => (
            <button
              key={conv.id}
              type="button"
              className="history-item"
              onClick={() => onOpenConversation(conv.id)}
            >
              <div>
                <div style={{ fontWeight: 600, color: 'var(--text-primary)' }}>
                  {conv.title}
                </div>
                <div className="page-subtitle" style={{ fontSize: '0.8rem' }}>
                  Created {new Date(conv.created_at).toLocaleString()}
                </div>
              </div>
              <div className="repo-actions">
                {activeConversationId === conv.id && (
                  <span className="badge badge-completed">Active</span>
                )}
                <span className="btn btn-secondary btn-sm">Open</span>
              </div>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
