import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowUpRight, AudioLines, CheckCircle2, File, FileArchive, FileImage, FileText, Film, FolderOpen, LoaderCircle, MessageCircle, RefreshCw, Search, Send, Sparkles, UploadCloud, X } from 'lucide-react'
import './App.css'

const MAX_FILE_SIZE = 50 * 1024 * 1024
const API_BASE = (import.meta.env.VITE_API_BASE_URL || '').replace(/\/$/, '')

const categories = [
  { name: 'Documents', icon: FileText, extensions: ['pdf', 'doc', 'docx', 'txt', 'md', 'rtf', 'csv', 'xls', 'xlsx', 'ppt', 'pptx'] },
  { name: 'Images', icon: FileImage, extensions: ['jpg', 'jpeg', 'png', 'gif', 'webp', 'svg', 'bmp', 'heic', 'tif', 'tiff'] },
  { name: 'Audio', icon: AudioLines, extensions: ['mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac'] },
  { name: 'Video', icon: Film, extensions: ['mp4', 'mov', 'mkv', 'webm', 'avi', 'm4v'] },
  { name: 'Archives', icon: FileArchive, extensions: ['zip', 'rar', '7z', 'tar', 'gz'] },
  { name: 'Other', icon: File, extensions: [] },
]

function categoryFor(name) {
  const extension = name.includes('.') ? name.split('.').pop().toLowerCase() : ''
  return categories.find((category) => category.extensions.includes(extension)) || categories[categories.length - 1]
}

function displayName(key) {
  const name = key.split('/').pop()
  return key.startsWith('uploads/') ? name.replace(/^[a-f0-9]{32}-/, '') : name
}

function fileName(file) {
  return file.filename || displayName(file.key)
}

function fileStatus(status) {
  if (status === 'INDEXED') return 'Ready to search'
  if (status === 'queued') return 'Uploaded · waiting for processing'
  if (status === 'processing') return 'Processing'
  if (status === 'processing_failed') return 'Processing failed · retry pending'
  if (status === 'upload_failed') return 'Upload failed'
  if (status === 'uploading') return 'Finishing upload'
  return 'Stored file'
}

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function sourceLocation(source) {
  const timestamp = source.start_seconds ?? source.timestamp_seconds
  if (source.page != null) return `Page ${source.page}`
  if (timestamp != null) return `${Math.floor(timestamp / 60)}:${String(Math.floor(timestamp % 60)).padStart(2, '0')}`
  return source.source === 'ocr' ? 'Image text' : ''
}

function uploadFile(file, onProgress) {
  return new Promise((resolve, reject) => {
    const request = new XMLHttpRequest()
    request.open('POST', `${API_BASE}/api/uploads?filename=${encodeURIComponent(file.name)}`)
    request.setRequestHeader('Content-Type', file.type || 'application/octet-stream')
    request.upload.onprogress = (event) => {
      if (event.lengthComputable) onProgress(Math.round((event.loaded / event.total) * 100))
    }
    request.onerror = () => reject(new Error('Could not reach the upload service.'))
    request.onabort = () => reject(new Error('Upload was interrupted.'))
    request.onload = () => {
      let data = {}
      try { data = JSON.parse(request.responseText) } catch { /* use the fallback message */ }
      if (request.status >= 200 && request.status < 300) resolve(data)
      else reject(new Error(data.error || 'Upload failed. Please try again.'))
    }
    request.send(file)
  })
}

async function fetchFiles(signal) {
  const response = await fetch(`${API_BASE}/api/files`, { signal })
  const data = await response.json()
  if (!response.ok) throw new Error(data.error || 'Could not load your files.')
  return data.files || []
}

function App() {
  const chatThreadRef = useRef(null)
  const [queue, setQueue] = useState([])
  const [files, setFiles] = useState([])
  const [dragging, setDragging] = useState(false)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [messages, setMessages] = useState([])
  const [question, setQuestion] = useState('')
  const [chatBusy, setChatBusy] = useState(false)
  const [chatError, setChatError] = useState('')

  useEffect(() => {
    if (messages.length && chatThreadRef.current) {
      chatThreadRef.current.scrollTop = chatThreadRef.current.scrollHeight
    }
  }, [messages, chatBusy])

  const loadFiles = useCallback(async (signal) => {
    try {
      setFiles(await fetchFiles(signal))
      setError('')
    } catch (err) {
      if (err.name === 'AbortError') return
      setError(err.message === 'Failed to fetch' ? 'Could not connect to the upload service.' : err.message)
    } finally {
      if (!signal?.aborted) setLoading(false)
    }
  }, [])

  const hasProcessingFiles = files.some((file) => ['queued', 'processing', 'processing_failed', 'uploading'].includes(file.status))
  useEffect(() => {
    if (!hasProcessingFiles) return undefined
    const interval = setInterval(() => loadFiles(), 4000)
    return () => clearInterval(interval)
  }, [hasProcessingFiles, loadFiles])

  useEffect(() => {
    const controller = new AbortController()
    fetchFiles(controller.signal)
      .then((result) => { setFiles(result); setError(''); setLoading(false) })
      .catch((err) => {
        if (err.name !== 'AbortError') {
          setError(err.message === 'Failed to fetch' ? 'Could not connect to the upload service.' : err.message)
          setLoading(false)
        }
      })
    return () => controller.abort()
  }, [])

  function addFiles(fileList) {
    // FileList changes when the input is cleared; copy it before scheduling state.
    const selectedFiles = Array.from(fileList)
    setQueue((current) => [...current, ...selectedFiles.map((file) => ({
      id: crypto.randomUUID(), file, progress: 0,
      status: file.size > MAX_FILE_SIZE ? 'error' : 'ready',
      error: file.size > MAX_FILE_SIZE ? 'Exceeds the 50 MB file limit.' : '',
    }))])
  }

  function updateItem(id, update) {
    setQueue((current) => current.map((item) => item.id === id ? { ...item, ...update } : item))
  }

  async function startUploads() {
    const pending = queue.filter((item) => item.status === 'ready' || (item.status === 'error' && item.file.size <= MAX_FILE_SIZE))
    if (!pending.length || busy) return
    setBusy(true)
    for (const item of pending) {
      updateItem(item.id, { status: 'uploading', progress: 0, error: '' })
      try {
        await uploadFile(item.file, (progress) => updateItem(item.id, { progress }))
        updateItem(item.id, { status: 'done', progress: 100 })
      } catch (err) {
        updateItem(item.id, { status: 'error', error: err.message })
      }
    }
    setBusy(false)
    setLoading(true)
    await loadFiles()
  }

  function refreshFiles() {
    setLoading(true)
    loadFiles()
  }

  async function sendQuestion(event) {
    event.preventDefault()
    const message = question.trim()
    if (!message || chatBusy) return
    const history = messages.slice(-8).map(({ role, content }) => ({ role, content: content.slice(0, 2000) }))
    setMessages((current) => [...current, { role: 'user', content: message }])
    setQuestion('')
    setChatError('')
    setChatBusy(true)
    try {
      const response = await fetch(`${API_BASE}/api/chat`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ message, history }),
      })
      const data = await response.json()
      if (!response.ok) throw new Error(data.error || 'Could not answer your question.')
      setMessages((current) => [...current, { role: 'assistant', content: data.answer, sources: data.sources, visualMatches: data.visual_matches }])
    } catch (err) {
      setChatError(err.message === 'Failed to fetch' ? 'Could not connect to the chat service.' : err.message)
      setQuestion(message)
      setMessages((current) => current.slice(0, -1))
    } finally {
      setChatBusy(false)
    }
  }

  const waiting = queue.filter((item) => item.status === 'ready' || (item.status === 'error' && item.file.size <= MAX_FILE_SIZE)).length
  const grouped = categories.map((category) => ({ ...category, files: files.filter((file) => categoryFor(fileName(file)).name === category.name) })).filter((category) => category.files.length)

  return (
    <div className="app">
      <header className="topbar"><a className="brand" href="#top"><span className="brand-mark"><Search size={19} strokeWidth={2.4} /></span>omni<span>seek</span></a><nav className="top-nav"><a href="#chat" className="top-link">Ask your files</a><a href="#activity" className="top-link">Upload activity <ArrowUpRight size={15} /></a></nav></header>
      <main id="top" className="main">
        <section className="intro"><div className="eyebrow"><span /> YOUR KNOWLEDGE, CONNECTED</div><h1>OmniSeek<span>.</span></h1><p>A multimodal semantic search engine.</p><div className="intro-line">One place for your documents, images, audio, and video.</div></section>
        <section className="upload-card" aria-labelledby="upload-title"><div className="section-heading"><div><span className="section-kicker">GET STARTED</span><h2 id="upload-title">Upload files</h2><p>Add files to your OmniSeek workspace.</p></div><div className="heading-icon"><UploadCloud size={21} /></div></div>
          <div className={`dropzone ${dragging ? 'dragging' : ''}`} onDragOver={(event) => { event.preventDefault(); setDragging(true) }} onDragLeave={(event) => { event.preventDefault(); setDragging(false) }} onDrop={(event) => { event.preventDefault(); setDragging(false); addFiles(event.dataTransfer.files) }}>
            <div className="upload-icon"><UploadCloud size={25} /></div><h3>Drop files here</h3><p>or <label className="text-button browse-label">browse your computer<input className="browse-input" type="file" multiple aria-label="Browse your computer" onChange={(event) => { addFiles(event.target.files); event.target.value = '' }} /></label></p><span>Up to 50 MB each</span>
          </div>
          {queue.length > 0 && <div className="queue" aria-label="Selected files" aria-live="polite">{queue.map((item) => <div className="queue-row" key={item.id}><File size={17} /><div className="queue-name"><strong>{item.file.name}</strong><small>{item.status === 'error' ? `Upload failed: ${item.error}` : item.status === 'uploading' ? (item.progress === 100 ? 'Saving to storage…' : `Uploading ${item.progress}%`) : item.status === 'done' ? 'Uploaded to S3 · waiting for processing' : `Ready to upload · ${formatSize(item.file.size)}`}</small>{item.status === 'uploading' && <div className="progress"><span style={{ width: `${item.progress}%` }} /></div>}</div>{item.status === 'done' && <CheckCircle2 size={17} className="success" />}{item.status !== 'uploading' && <button className="icon-button" disabled={busy} aria-label={`Remove ${item.file.name} from list`} onClick={() => setQueue((current) => current.filter((entry) => entry.id !== item.id))}><X size={16} /></button>}</div>)}</div>}
          <div className="upload-actions"><span>{waiting ? 'Ready to upload. Click the button to save your files.' : 'Files are stored in your connected S3 bucket.'}</span><button className="primary-button" onClick={startUploads} disabled={!waiting || busy}>{busy ? <><LoaderCircle className="spin" size={16} /> Uploading</> : <><UploadCloud size={16} /> {waiting ? `Upload ${waiting} ${waiting === 1 ? 'file' : 'files'}` : 'Upload files'}</>}</button></div>
        </section>
        <section className="chat-card" id="chat" aria-labelledby="chat-title">
          <div className="section-heading"><div><span className="section-kicker">ASK YOUR FILES</span><h2 id="chat-title">Find the answers inside</h2><p>Ask a question and explore the sources behind the answer.</p></div><div className="heading-icon"><MessageCircle size={21} /></div></div>
          <div className="chat-thread" ref={chatThreadRef} aria-live="polite" aria-label="Conversation">
            {messages.length === 0 && <div className="chat-welcome"><span className="chat-welcome-icon"><Sparkles size={19} /></span><strong>What would you like to know?</strong><p>Ask about an indexed document, image, or video.</p></div>}
            {messages.map((message, index) => <div className={`chat-message ${message.role}`} key={index}>
              <span className="chat-role">{message.role === 'user' ? 'YOU' : 'OMNISEEK'}</span><div className="chat-bubble">{message.content}</div>
              {message.sources?.length > 0 && <div className="chat-sources"><span>REFERENCES</span>{message.sources.map((source, sourceIndex) => <div className="chat-source" key={`${source.file_id}-${sourceIndex}`}><FileText size={14} /><span><strong>[{sourceIndex + 1}] {source.filename}</strong>{sourceLocation(source) && <small>{sourceLocation(source)}</small>}</span></div>)}</div>}
              {message.visualMatches?.length > 0 && <div className="chat-sources"><span>VISUAL MATCHES</span>{message.visualMatches.map((source, sourceIndex) => source.source === 'image' ? <a className="visual-match" key={`${source.file_id}-${sourceIndex}`} href={`${API_BASE}/api/files/${encodeURIComponent(source.file_id)}/preview`} target="_blank" rel="noreferrer"><img src={`${API_BASE}/api/files/${encodeURIComponent(source.file_id)}/preview`} alt={`Matching image: ${source.filename}`} loading="lazy" /><strong>{source.filename}</strong></a> : <div className="chat-source" key={`${source.file_id}-${sourceIndex}`}><FileImage size={14} /><span><strong>{source.filename}</strong>{sourceLocation(source) && <small>{sourceLocation(source)}</small>}</span></div>)}</div>}
            </div>)}
            {chatBusy && <div className="chat-thinking"><LoaderCircle className="spin" size={15} /> Searching your files…</div>}
          </div>
          {chatError && <p className="chat-error" role="alert">{chatError}</p>}
          <form className="chat-form" onSubmit={sendQuestion}><label className="sr-only" htmlFor="chat-question">Ask a question about your files</label><input id="chat-question" value={question} onChange={(event) => setQuestion(event.target.value)} placeholder="Ask something about your files…" maxLength={2000} disabled={chatBusy} /><button type="submit" disabled={!question.trim() || chatBusy} aria-label="Send question"><Send size={17} /></button></form>
          <p className="chat-note">Answers use indexed text. Relevant excerpts are sent to Groq.</p>
        </section>
        <section className="activity" id="activity"><div className="activity-heading"><div><span className="section-kicker">YOUR FILES</span><h2>Upload activity <span>{files.length}</span></h2><p>Files in your connected storage, grouped by type.</p></div><button className="refresh" onClick={refreshFiles} disabled={loading} aria-label="Refresh files"><RefreshCw size={16} className={loading ? 'spin' : ''} /><span>Refresh</span></button></div>
          {loading && <div className="empty"><LoaderCircle size={22} className="spin" /><p>Loading files…</p></div>}
          {!loading && error && <div className="empty error" role="alert"><FolderOpen size={24} /><strong>Couldn’t load files</strong><p>{error}</p><button onClick={refreshFiles}>Try again</button></div>}
          {!loading && !error && files.length === 0 && <div className="empty"><FolderOpen size={24} /><strong>No files yet</strong><p>Upload a file to see it here.</p></div>}
          {!loading && !error && grouped.map((category) => { const Icon = category.icon; return <div className="category" key={category.name}><div className="category-title"><span className="category-icon"><Icon size={17} /></span><strong>{category.name}</strong><span>{category.files.length}</span></div><div className="file-list">{category.files.map((file) => <div className="file-row" key={file.key}><File size={16} /><div><strong title={fileName(file)}>{fileName(file)}</strong><small>{fileStatus(file.status)}</small></div><span>{formatSize(file.size)}</span></div>)}</div></div> })}
        </section>
        <footer>OmniSeek <span>·</span> Multimodal semantic search</footer>
      </main>
    </div>
  )
}
export default App
