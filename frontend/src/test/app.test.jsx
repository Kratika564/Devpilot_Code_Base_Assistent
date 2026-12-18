import { useState } from 'react'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import AppLayout from '../components/AppLayout'
import CodebaseChat from '../components/CodebaseChat'
import RepositorySettings from '../components/RepositorySettings'
import { AuthProvider } from '../context/AuthContext'
import ConnectRepositoryPage from '../pages/ConnectRepositoryPage'
import DashboardPage from '../pages/DashboardPage'
import LoginPage from '../pages/LoginPage'
import RegisterPage from '../pages/RegisterPage'
import * as api from '../services/api'

vi.mock('../services/api', async () => {
  const actual = await vi.importActual('../services/api')
  return {
    ...actual,
    loginUser: vi.fn(),
    registerUser: vi.fn(),
    getCurrentUser: vi.fn(),
    getRepositories: vi.fn(),
    indexRepository: vi.fn(),
    connectRepository: vi.fn(),
    getProviders: vi.fn(),
    streamAskQuestion: vi.fn(),
  }
})

function renderWithAuth(ui, { initialEntries = ['/'] } = {}) {
  return render(
    <AuthProvider>
      <MemoryRouter initialEntries={initialEntries}>{ui}</MemoryRouter>
    </AuthProvider>,
  )
}

describe('LoginPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('validates email and password before calling API', async () => {
    renderWithAuth(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
      </Routes>,
      { initialEntries: ['/login'] },
    )

    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Please enter a valid email address.')
    expect(api.loginUser).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'user@example.com' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Password is required.')
    expect(api.loginUser).not.toHaveBeenCalled()
  })

  it('signs in and navigates to dashboard on valid credentials', async () => {
    api.loginUser.mockResolvedValue({
      access_token: 'jwt-token-123',
      user: { id: 'u1', username: 'kratika', email: 'kratika@example.com' },
    })
    api.getCurrentUser.mockResolvedValue({
      id: 'u1',
      username: 'kratika',
      email: 'kratika@example.com',
    })

    renderWithAuth(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="/" element={<div>Dashboard Home</div>} />
      </Routes>,
      { initialEntries: ['/login'] },
    )

    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'kratika@example.com' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'StrongPass123' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))

    await waitFor(() => {
      expect(screen.getByText('Dashboard Home')).toBeInTheDocument()
    })
    expect(api.loginUser).toHaveBeenCalledWith({
      email: 'kratika@example.com',
      password: 'StrongPass123',
    })
    expect(localStorage.getItem('devpilot_access_token')).toBe('jwt-token-123')
  })

  it('displays server error when login fails', async () => {
    api.loginUser.mockRejectedValue(new Error('Invalid email or password'))

    renderWithAuth(
      <Routes>
        <Route path="/login" element={<LoginPage />} />
      </Routes>,
      { initialEntries: ['/login'] },
    )

    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'user@example.com' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'wrongpass' } })
    fireEvent.click(screen.getByRole('button', { name: 'Sign In' }))

    await waitFor(() => {
      expect(screen.getByRole('alert')).toHaveTextContent('Invalid email or password')
    })
  })
})

describe('RegisterPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('validates username, password length, and confirmation', () => {
    renderWithAuth(
      <Routes>
        <Route path="/register" element={<RegisterPage />} />
      </Routes>,
      { initialEntries: ['/register'] },
    )

    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'ab' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create Account' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Username must be at least 3 characters.')

    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'devuser' } })
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'dev@example.com' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'short' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create Account' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Password must be at least 8 characters.')

    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'ValidPass123' } })
    fireEvent.change(screen.getByLabelText('Confirm Password'), { target: { value: 'Mismatch123' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create Account' }))
    expect(screen.getByRole('alert')).toHaveTextContent('Passwords do not match.')
    expect(api.registerUser).not.toHaveBeenCalled()
  })

  it('registers, logs in, and redirects on valid input', async () => {
    api.registerUser.mockResolvedValue({ id: 'u2', username: 'devuser', email: 'dev@example.com' })
    api.loginUser.mockResolvedValue({
      access_token: 'reg-token',
      user: { id: 'u2', username: 'devuser', email: 'dev@example.com' },
    })
    api.getCurrentUser.mockResolvedValue({ id: 'u2', username: 'devuser', email: 'dev@example.com' })

    renderWithAuth(
      <Routes>
        <Route path="/register" element={<RegisterPage />} />
        <Route path="/" element={<div>Dashboard After Register</div>} />
      </Routes>,
      { initialEntries: ['/register'] },
    )

    fireEvent.change(screen.getByLabelText('Username'), { target: { value: 'devuser' } })
    fireEvent.change(screen.getByLabelText('Email'), { target: { value: 'dev@example.com' } })
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'ValidPass123' } })
    fireEvent.change(screen.getByLabelText('Confirm Password'), { target: { value: 'ValidPass123' } })
    fireEvent.click(screen.getByRole('button', { name: 'Create Account' }))

    await waitFor(() => {
      expect(screen.getByText('Dashboard After Register')).toBeInTheDocument()
    })
    expect(api.registerUser).toHaveBeenCalledTimes(1)
  })
})

describe('DashboardPage & AppLayout', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.setItem('devpilot_access_token', 'valid-token')
    api.getCurrentUser.mockResolvedValue({
      id: 'u1',
      username: 'kratika',
      email: 'kratika@example.com',
    })
  })

  it('renders connected repositories and triggers manual indexing', async () => {
    api.getRepositories.mockResolvedValue([
      {
        id: 'repo-1',
        owner: 'octocat',
        name: 'Spoon-Knife',
        github_url: 'https://github.com/octocat/Spoon-Knife',
        indexing_status: 'pending',
        latest_commit_sha: 'abcdef123456',
        created_at: '2026-12-18T10:00:00Z',
      },
      {
        id: 'repo-2',
        owner: 'acme',
        name: 'api',
        github_url: 'https://github.com/acme/api',
        indexing_status: 'completed',
        latest_commit_sha: '999888777666',
        created_at: '2026-12-18T10:00:00Z',
      },
    ])
    api.indexRepository.mockResolvedValue({ indexing_status: 'completed' })

    renderWithAuth(
      <Routes>
        <Route path="/" element={<AppLayout />}>
          <Route index element={<DashboardPage />} />
        </Route>
        <Route path="/login" element={<div>Login Screen</div>} />
      </Routes>,
    )

    await waitFor(() => {
      expect(screen.getByText('Spoon-Knife')).toBeInTheDocument()
      expect(screen.getByText('octocat')).toBeInTheDocument()
      expect(screen.getByText('api')).toBeInTheDocument()
      expect(screen.getByText('acme')).toBeInTheDocument()
    })

    const indexButton = screen.getByRole('button', { name: 'Index Now' })
    fireEvent.click(indexButton)

    await waitFor(() => {
      expect(api.indexRepository).toHaveBeenCalledWith('repo-1', 'valid-token')
    })

    fireEvent.click(screen.getByRole('button', { name: 'Logout' }))
    await waitFor(() => {
      expect(screen.getByText('Login Screen')).toBeInTheDocument()
    })
    expect(localStorage.getItem('devpilot_access_token')).toBeNull()
  })
})

describe('ConnectRepositoryPage', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.setItem('devpilot_access_token', 'valid-token')
    api.getCurrentUser.mockResolvedValue({ id: 'u1', username: 'kratika', email: 'k@example.com' })
  })

  it('rejects non-GitHub URLs and submits valid GitHub repository URLs', async () => {
    api.connectRepository.mockResolvedValue({ id: 'repo-99' })

    renderWithAuth(
      <Routes>
        <Route path="/connect" element={<ConnectRepositoryPage />} />
        <Route path="/repositories/:repositoryId" element={<div>Repo Detail 99</div>} />
      </Routes>,
      { initialEntries: ['/connect'] },
    )

    fireEvent.change(screen.getByLabelText('GitHub Repository URL'), {
      target: { value: 'https://gitlab.com/user/repo' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Connect Repository' }))

    expect(screen.getByRole('alert')).toHaveTextContent(
      'Enter a valid public GitHub URL like https://github.com/owner/repository',
    )
    expect(api.connectRepository).not.toHaveBeenCalled()

    fireEvent.change(screen.getByLabelText('GitHub Repository URL'), {
      target: { value: 'https://github.com/octocat/Spoon-Knife' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Connect Repository' }))

    await waitFor(() => {
      expect(screen.getByText('Repo Detail 99')).toBeInTheDocument()
    })
    expect(api.connectRepository).toHaveBeenCalledWith(
      'https://github.com/octocat/Spoon-Knife',
      'valid-token',
    )
  })
})

describe('CodebaseChat', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.setItem('devpilot_access_token', 'valid-token')
    api.getCurrentUser.mockResolvedValue({ id: 'u1', username: 'kratika', email: 'k@example.com' })
    api.getProviders.mockResolvedValue([
      {
        name: 'openai',
        default_model: 'gemini-2.5-flash',
        models: ['gemini-2.5-flash', 'gemini-2.0-flash'],
      },
      {
        name: 'ollama',
        default_model: 'qwen2.5-coder:3b',
        models: ['qwen2.5-coder:3b', 'llama3.2:latest'],
      },
    ])
  })

  function ChatHarness({ onSelectCitation }) {
    const [messages, setMessages] = useState([])
    const [conversationId, setConversationId] = useState(null)
    return (
      <CodebaseChat
        repository={{
          id: 'repo-1',
          owner: 'octocat',
          name: 'Spoon-Knife',
          indexing_status: 'completed',
        }}
        conversationId={conversationId}
        messages={messages}
        setMessages={setMessages}
        onConversationCreated={setConversationId}
        onSelectCitation={onSelectCitation}
        onNewConversation={() => setMessages([])}
        onReindexClick={vi.fn()}
        reindexing={false}
      />
    )
  }

  it('allows switching providers, streaming responses, and clicking citations', async () => {
    const onSelectCitation = vi.fn()
    api.streamAskQuestion.mockImplementation(async ({ onChunk, onDone }) => {
      onChunk('Auth happens in ')
      onChunk('auth.py')
      onDone({
        conversation_id: 'conv-12345678',
        answer: 'Auth happens in auth.py lines 10-25.',
        found_relevant_context: true,
        provider: 'ollama',
        model: 'qwen2.5-coder:3b',
        citations: [
          { file_path: 'routers/auth.py', start_line: 10, end_line: 25, similarity: 0.91 },
        ],
      })
    })

    renderWithAuth(<ChatHarness onSelectCitation={onSelectCitation} />)

    await waitFor(() => {
      expect(screen.getByLabelText('LLM Provider')).toHaveValue('openai')
    })

    fireEvent.change(screen.getByLabelText('LLM Provider'), { target: { value: 'ollama' } })
    expect(screen.getByLabelText('Model')).toHaveValue('qwen2.5-coder:3b')

    fireEvent.change(screen.getByPlaceholderText('Ask a question about Spoon-Knife...'), {
      target: { value: 'Where is auth implemented?' },
    })
    fireEvent.click(screen.getByRole('button', { name: 'Send Question' }))

    await waitFor(() => {
      expect(screen.getByText('Auth happens in auth.py lines 10-25.')).toBeInTheDocument()
    })

    const citationBtn = screen.getByRole('button', { name: /routers\/auth\.py:10-25/i })
    fireEvent.click(citationBtn)
    expect(onSelectCitation).toHaveBeenCalledWith(
      expect.objectContaining({ file_path: 'routers/auth.py', start_line: 10, end_line: 25 }),
    )
  })
})

describe('RepositorySettings', () => {
  it('supports re-index action and two-step delete confirmation', () => {
    const onReindex = vi.fn()
    const onDelete = vi.fn()

    render(
      <RepositorySettings
        repository={{
          owner: 'octocat',
          name: 'Spoon-Knife',
          indexing_status: 'completed',
          indexed_commit_sha: 'abc123',
          latest_commit_sha: 'abc123',
          github_url: 'https://github.com/octocat/Spoon-Knife',
        }}
        onReindex={onReindex}
        reindexing={false}
        reindexSummary={null}
        reindexError=""
        onDelete={onDelete}
        deleting={false}
        deleteError=""
      />,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Re-index Repository' }))
    expect(onReindex).toHaveBeenCalledTimes(1)

    fireEvent.click(screen.getByRole('button', { name: 'Delete Repository' }))
    expect(onDelete).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Confirm Delete Repository' }))
    expect(onDelete).toHaveBeenCalledTimes(1)
  })
})
