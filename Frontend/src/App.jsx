import { useCallback, useEffect, useRef, useState } from 'react'
import { ArrowUpRight, AudioLines, CheckCircle2, File, FileArchive, FileImage, FileText, Film, FolderOpen, LoaderCircle, RefreshCw, Search, UploadCloud, X } from 'lucide-react'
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

function formatSize(bytes) {
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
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
  const inputRef = useRef(null)
  const [queue, setQueue] = useState([])
  const [files, setFiles] = useState([])
  const [dragging, setDragging] = useState(false)
  const [busy, setBusy] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')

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
    setQueue((current) => [...current, ...Array.from(fileList).map((file) => ({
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

  const waiting = queue.filter((item) => item.status === 'ready' || (item.status === 'error' && item.file.size <= MAX_FILE_SIZE)).length
  const grouped = categories.map((category) => ({ ...category, files: files.filter((file) => categoryFor(displayName(file.key)).name === category.name) })).filter((category) => category.files.length)

  return (
    <div className="app">
      <header className="topbar"><a className="brand" href="#top"><span className="brand-mark"><Search size={19} strokeWidth={2.4} /></span>omni<span>seek</span></a><a href="#activity" className="top-link">Upload activity <ArrowUpRight size={15} /></a></header>
      <main id="top" className="main">
        <section className="intro"><div className="eyebrow"><span /> YOUR KNOWLEDGE, CONNECTED</div><h1>OmniSeek<span>.</span></h1><p>A multimodal semantic search engine.</p><div className="intro-line">One place for your documents, images, audio, and video.</div></section>
        <section className="upload-card" aria-labelledby="upload-title"><div className="section-heading"><div><span className="section-kicker">GET STARTED</span><h2 id="upload-title">Upload files</h2><p>Add files to your OmniSeek workspace.</p></div><div className="heading-icon"><UploadCloud size={21} /></div></div>
          <div className={`dropzone ${dragging ? 'dragging' : ''}`} onDragOver={(event) => { event.preventDefault(); setDragging(true) }} onDragLeave={(event) => { event.preventDefault(); setDragging(false) }} onDrop={(event) => { event.preventDefault(); setDragging(false); addFiles(event.dataTransfer.files) }}>
            <div className="upload-icon"><UploadCloud size={25} /></div><h3>Drop files here</h3><p>or <button className="text-button" onClick={() => inputRef.current?.click()}>browse your computer</button></p><input ref={inputRef} type="file" multiple hidden onChange={(event) => { addFiles(event.target.files); event.target.value = '' }} /><span>All file types · Up to 50 MB each</span>
          </div>
          {queue.length > 0 && <div className="queue" aria-label="Selected files">{queue.map((item) => <div className="queue-row" key={item.id}><File size={17} /><div className="queue-name"><strong>{item.file.name}</strong><small>{item.status === 'error' ? item.error : item.status === 'uploading' ? (item.progress === 100 ? 'Saving to storage…' : `Uploading ${item.progress}%`) : item.status === 'done' ? 'Uploaded' : formatSize(item.file.size)}</small>{item.status === 'uploading' && <div className="progress"><span style={{ width: `${item.progress}%` }} /></div>}</div>{item.status === 'done' && <CheckCircle2 size={17} className="success" />}{item.status !== 'uploading' && <button className="icon-button" disabled={busy} aria-label={`Remove ${item.file.name} from list`} onClick={() => setQueue((current) => current.filter((entry) => entry.id !== item.id))}><X size={16} /></button>}</div>)}</div>}
          <div className="upload-actions"><span>Files are stored in your connected S3 bucket.</span><button className="primary-button" onClick={startUploads} disabled={!waiting || busy}>{busy ? <><LoaderCircle className="spin" size={16} /> Uploading</> : <><UploadCloud size={16} /> {waiting ? `Upload ${waiting} ${waiting === 1 ? 'file' : 'files'}` : 'Upload files'}</>}</button></div>
        </section>
        <section className="activity" id="activity"><div className="activity-heading"><div><span className="section-kicker">YOUR FILES</span><h2>Upload activity <span>{files.length}</span></h2><p>Files in your connected storage, grouped by type.</p></div><button className="refresh" onClick={refreshFiles} disabled={loading} aria-label="Refresh files"><RefreshCw size={16} className={loading ? 'spin' : ''} /><span>Refresh</span></button></div>
          {loading && <div className="empty"><LoaderCircle size={22} className="spin" /><p>Loading files…</p></div>}
          {!loading && error && <div className="empty error" role="alert"><FolderOpen size={24} /><strong>Couldn’t load files</strong><p>{error}</p><button onClick={refreshFiles}>Try again</button></div>}
          {!loading && !error && files.length === 0 && <div className="empty"><FolderOpen size={24} /><strong>No files yet</strong><p>Upload a file to see it here.</p></div>}
          {!loading && !error && grouped.map((category) => { const Icon = category.icon; return <div className="category" key={category.name}><div className="category-title"><span className="category-icon"><Icon size={17} /></span><strong>{category.name}</strong><span>{category.files.length}</span></div><div className="file-list">{category.files.map((file) => <div className="file-row" key={file.key}><File size={16} /><div><strong title={file.key}>{displayName(file.key)}</strong><small>{file.key.startsWith('uploads/') ? 'Uploaded file' : file.key}</small></div><span>{formatSize(file.size)}</span></div>)}</div></div> })}
        </section>
        <footer>OmniSeek <span>·</span> Multimodal semantic search</footer>
      </main>
    </div>
  )
}
export default App
