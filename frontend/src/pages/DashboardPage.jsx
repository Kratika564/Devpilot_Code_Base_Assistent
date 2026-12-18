import { useCallback, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import { getRepositories, indexRepository } from '../services/api'

function statusBadgeClass(status) {
  if (status === 'completed' || status === 'indexed') return 'badge badge-completed'
  if (status === 'failed') return 'badge badge-failed'
  return 'badge badge-pending'
}

export default function DashboardPage() {
  const { token } = useAuth()
  const [repositories, setRepositories] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [indexingId, setIndexingId] = useState(null)

  const loadRepositories = useCallback(
    async ({ silent = false } = {}) => {
      if (!token) return
      if (!silent) setLoading(true)
      try {
        const list = await getRepositories(token)
        setRepositories(list)
        setError('')
      } catch (err) {
        if (!silent) {
          setError(err.message || 'Failed to load repositories.')
        }
      } finally {
        if (!silent) setLoading(false)
      }
    },
    [token],
  )

  useEffect(() => {
    loadRepositories()
  }, [loadRepositories])

  useEffect(() => {
    const hasActiveJob = repositories.some(
      (repo) => repo.indexing_status === 'pending' || repo.indexing_status === 'indexing',
    )
    if (!hasActiveJob) return undefined

    const timer = setInterval(() => {
      loadRepositories({ silent: true })
    }, 1500)
    return () => clearInterval(timer)
  }, [repositories, loadRepositories])

  const handleIndexNow = async (repoId) => {
    setError('')
    setIndexingId(repoId)
    try {
      await indexRepository(repoId, token)
      await loadRepositories({ silent: true })
    } catch (err) {
      setError(err.message || 'Indexing failed.')
      await loadRepositories({ silent: true })
    } finally {
      setIndexingId(null)
    }
  }

  return (
    <section>
      <div className="page-header">
        <div>
          <h1 className="page-title">Repositories</h1>
          <p className="page-subtitle">
            Manage connected GitHub codebases, inspect indexing status, and launch AI chat.
          </p>
        </div>

        <div className="repo-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => loadRepositories()}
            disabled={loading}
          >
            Refresh
          </button>
          <Link to="/connect" className="btn btn-primary">
            + Connect Repository
          </Link>
        </div>
      </div>

      {error && (
        <div className="alert alert-error" role="alert" style={{ marginBottom: 16 }}>
          {error}
        </div>
      )}

      {loading ? (
        <div className="card empty-state">Loading connected repositories...</div>
      ) : repositories.length === 0 ? (
        <div className="card empty-state">
          <h2 style={{ marginTop: 0 }}>No repositories connected yet</h2>
          <p style={{ maxWidth: 460, margin: '8px auto 18px' }}>
            Connect a public GitHub repository to parse its code with Tree-sitter, generate
            vector embeddings, and ask questions with line-level citations.
          </p>
          <Link to="/connect" className="btn btn-primary">
            Connect Your First Repository
          </Link>
        </div>
      ) : (
        <div className="repo-grid">
          {repositories.map((repo) => (
            <article key={repo.id} className="repo-card">
              <div>
                <div className="repo-card-header">
                  <div>
                    <div className="repo-owner">{repo.owner}</div>
                    <h2 className="repo-name">{repo.name}</h2>
                  </div>
                  <span className={statusBadgeClass(repo.indexing_status)}>
                    {repo.indexing_status}
                  </span>
                </div>

                <div className="repo-meta" style={{ marginTop: 12 }}>
                  <a href={repo.github_url} target="_blank" rel="noreferrer">
                    {repo.github_url}
                  </a>
                  {repo.indexing_progress && (
                    <span style={{ color: 'var(--accent)' }}>{repo.indexing_progress}</span>
                  )}
                  {(repo.indexed_commit_sha || repo.latest_commit_sha) && (
                    <span>
                      Indexed Commit:{' '}
                      <code className="mono">
                        {(repo.indexed_commit_sha || repo.latest_commit_sha).slice(0, 7)}
                      </code>
                    </span>
                  )}
                  <span>
                    Added: {new Date(repo.created_at).toLocaleDateString()}
                  </span>
                </div>
              </div>

              <div className="repo-actions">
                <Link to={`/repositories/${repo.id}`} className="btn btn-primary btn-sm">
                  Open Workspace
                </Link>
                {(repo.indexing_status === 'pending' || repo.indexing_status === 'failed') && (
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    onClick={() => handleIndexNow(repo.id)}
                    disabled={indexingId === repo.id}
                  >
                    {indexingId === repo.id ? 'Indexing...' : 'Index Now'}
                  </button>
                )}
              </div>
            </article>
          ))}
        </div>
      )}
    </section>
  )
}
