import { useState } from 'react'

export default function RepositorySettings({
  repository,
  onReindex,
  reindexing,
  reindexSummary,
  reindexError,
  onDelete,
  deleting,
  deleteError,
}) {
  const [confirmDelete, setConfirmDelete] = useState(false)

  return (
    <div className="form-stack">
      <div className="card">
        <h2 style={{ marginTop: 0, fontSize: '1.15rem' }}>Repository Details</h2>
        <div className="detail-grid">
          <div className="detail-box">
            <div className="detail-label">Repository</div>
            <div style={{ fontWeight: 600 }}>
              {repository.owner}/{repository.name}
            </div>
          </div>

          <div className="detail-box">
            <div className="detail-label">Indexing Status</div>
            <div>{repository.indexing_status}</div>
            {repository.indexing_progress && (
              <div style={{ fontSize: '0.8rem', color: 'var(--accent)', marginTop: 4 }}>
                {repository.indexing_progress}
              </div>
            )}
          </div>

          <div className="detail-box">
            <div className="detail-label">Indexed Commit SHA</div>
            <div className="mono" style={{ fontSize: '0.84rem', wordBreak: 'break-all' }}>
              {repository.indexed_commit_sha || 'Not indexed yet'}
            </div>
          </div>

          <div className="detail-box">
            <div className="detail-label">Latest Commit SHA</div>
            <div className="mono" style={{ fontSize: '0.84rem', wordBreak: 'break-all' }}>
              {repository.latest_commit_sha || 'N/A'}
            </div>
          </div>

          <div className="detail-box">
            <div className="detail-label">GitHub URL</div>
            <a href={repository.github_url} target="_blank" rel="noreferrer">
              {repository.github_url}
            </a>
          </div>
        </div>

        <div className="repo-actions">
          <button
            type="button"
            className="btn btn-primary"
            onClick={onReindex}
            disabled={reindexing || deleting}
          >
            {reindexing ? 'Re-indexing Repository...' : 'Re-index Repository'}
          </button>
        </div>

        {reindexError && (
          <div className="alert alert-error" role="alert" style={{ marginTop: 14 }}>
            {reindexError}
          </div>
        )}

        {reindexSummary && (
          <div className="alert alert-success" style={{ marginTop: 14 }}>
            Indexing {reindexSummary.indexing_status}: {reindexSummary.files_added} added,{' '}
            {reindexSummary.files_modified} modified, {reindexSummary.files_deleted} deleted,{' '}
            {reindexSummary.files_unchanged} unchanged, {reindexSummary.chunks_embedded} new
            chunks embedded ({reindexSummary.total_chunks} total chunks).
          </div>
        )}
      </div>

      <div className="card" style={{ borderColor: 'rgba(239, 68, 68, 0.35)' }}>
        <h2 style={{ marginTop: 0, fontSize: '1.15rem', color: '#fca5a5' }}>
          Danger Zone
        </h2>
        <p className="page-subtitle" style={{ marginBottom: 14 }}>
          Deleting this repository removes its cloned files, indexed chunks, embeddings, and
          conversation history permanently.
        </p>

        {deleteError && (
          <div className="alert alert-error" role="alert" style={{ marginBottom: 14 }}>
            {deleteError}
          </div>
        )}

        {!confirmDelete ? (
          <button
            type="button"
            className="btn btn-danger"
            onClick={() => setConfirmDelete(true)}
            disabled={deleting}
          >
            Delete Repository
          </button>
        ) : (
          <div className="repo-actions">
            <button
              type="button"
              className="btn btn-danger"
              onClick={onDelete}
              disabled={deleting}
            >
              {deleting ? 'Deleting...' : 'Confirm Delete Repository'}
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setConfirmDelete(false)}
              disabled={deleting}
            >
              Cancel
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
