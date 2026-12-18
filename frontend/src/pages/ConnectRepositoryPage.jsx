import { useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { useAuth } from '../context/AuthContext'
import { connectRepository } from '../services/api'

const GITHUB_URL_REGEX = /^https:\/\/(www\.)?github\.com\/[A-Za-z0-9-]+\/[A-Za-z0-9._-]+(\.git)?\/?$/

export default function ConnectRepositoryPage() {
  const { token } = useAuth()
  const navigate = useNavigate()

  const [githubUrl, setGithubUrl] = useState('')
  const [error, setError] = useState('')
  const [submitting, setSubmitting] = useState(false)

  const handleSubmit = async (event) => {
    event.preventDefault()
    setError('')

    const cleaned = githubUrl.trim()
    if (!GITHUB_URL_REGEX.test(cleaned)) {
      setError('Enter a valid public GitHub URL like https://github.com/owner/repository')
      return
    }

    setSubmitting(true)
    try {
      const repo = await connectRepository(cleaned, token)
      navigate(`/repositories/${repo.id}`)
    } catch (err) {
      setError(err.message || 'Failed to connect repository.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <section style={{ maxWidth: 640, margin: '0 auto' }}>
      <div className="page-header">
        <div>
          <h1 className="page-title">Connect GitHub Repository</h1>
          <p className="page-subtitle">
            Submit a public GitHub repository URL to clone and index its codebase.
          </p>
        </div>
        <Link to="/" className="btn btn-secondary btn-sm">
          Back to Dashboard
        </Link>
      </div>

      <div className="card">
        {error && (
          <div className="alert alert-error" role="alert" style={{ marginBottom: 16 }}>
            {error}
          </div>
        )}

        <form className="form-stack" onSubmit={handleSubmit} noValidate>
          <div className="field">
            <label htmlFor="github-url">GitHub Repository URL</label>
            <input
              id="github-url"
              type="url"
              className="input mono"
              placeholder="https://github.com/owner/repository"
              value={githubUrl}
              onChange={(e) => setGithubUrl(e.target.value)}
              disabled={submitting}
              required
            />
          </div>

          <p className="page-subtitle" style={{ fontSize: '0.84rem' }}>
            DevPilot clones public repositories only and automatically starts indexing
            supported source files in the background.
          </p>

          <div className="repo-actions">
            <button type="submit" className="btn btn-primary" disabled={submitting}>
              {submitting ? 'Cloning Repository...' : 'Connect Repository'}
            </button>
            <Link to="/" className="btn btn-secondary">
              Cancel
            </Link>
          </div>
        </form>
      </div>
    </section>
  )
}
