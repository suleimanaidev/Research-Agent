/**
 * DocumentsPanel.tsx — Upload documents into the Qdrant knowledge base.
 *
 * This is the "write" side of the RAG pipeline:
 *   - Pick or drag-and-drop a file (PDF / TXT / MD / CSV / JSON)
 *   - The backend chunks it, embeds it, and stores it in Qdrant
 *   - The research agent's kb_search node later queries these same chunks
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import { Database, FileText, Loader2, RefreshCw, Upload } from 'lucide-react'
import { getDocuments, uploadDocument } from '../../lib/api'
import type { DocumentInfo } from '../../lib/types'

export function DocumentsPanel() {
  const [documents, setDocuments] = useState<DocumentInfo[]>([])
  const [collection, setCollection] = useState('')
  const [loading, setLoading] = useState(true)
  const [uploading, setUploading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [dragging, setDragging] = useState(false)
  const inputRef = useRef<HTMLInputElement>(null)

  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await getDocuments()
      setDocuments(data.documents)
      setCollection(data.collection)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load documents')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  const handleFiles = useCallback(
    async (files: FileList | File[]) => {
      const file = Array.from(files)[0]
      if (!file) return

      setUploading(true)
      setError(null)
      setSuccess(null)
      try {
        const res = await uploadDocument(file)
        setSuccess(`"${res.filename}" uploaded — ${res.chunks} chunk(s) saved to "${res.collection}"`)
        await load()
      } catch (e) {
        setError(e instanceof Error ? e.message : 'Upload failed')
      } finally {
        setUploading(false)
      }
    },
    [load],
  )

  return (
    <div className="flex-1 min-h-0 overflow-y-auto">
      <div className="max-w-3xl mx-auto px-4 py-6 space-y-6">

        {/* ── Heading ──────────────────────────────────────────── */}
        <div>
          <h2 className="text-xl font-bold text-slate-900">Knowledge Base Documents</h2>
          <p className="text-sm text-slate-500 mt-1">
            Upload documents into Qdrant. The research agent will search these
            during the <span className="font-medium">knowledge base</span> step.
          </p>
        </div>

        {/* ── Upload drop zone ─────────────────────────────────── */}
        <div
          onClick={() => !uploading && inputRef.current?.click()}
          onDragOver={(e) => { e.preventDefault(); setDragging(true) }}
          onDragLeave={() => setDragging(false)}
          onDrop={(e) => {
            e.preventDefault()
            setDragging(false)
            if (!uploading && e.dataTransfer.files.length) handleFiles(e.dataTransfer.files)
          }}
          className={[
            'border-2 border-dashed rounded-xl p-8 text-center cursor-pointer transition-colors',
            dragging ? 'border-violet-500 bg-violet-50' : 'border-slate-300 bg-white hover:border-violet-400',
            uploading ? 'opacity-60 pointer-events-none' : '',
          ].join(' ')}
        >
          <input
            ref={inputRef}
            type="file"
            className="hidden"
            accept=".pdf,.txt,.md,.markdown,.csv,.json,.py,.html,.htm,.log"
            onChange={(e) => e.target.files && handleFiles(e.target.files)}
          />
          {uploading ? (
            <div className="flex flex-col items-center gap-3 text-violet-600">
              <Loader2 className="w-8 h-8 animate-spin" />
              <p className="text-sm font-medium">Uploading &amp; embedding…</p>
            </div>
          ) : (
            <div className="flex flex-col items-center gap-3">
              <Upload className="w-8 h-8 text-slate-400" />
              <div>
                <p className="text-sm font-medium text-slate-700">
                  Drag &amp; drop a file here, or <span className="text-violet-600">browse</span>
                </p>
                <p className="text-xs text-slate-400 mt-1">PDF · TXT · MD · CSV · JSON</p>
              </div>
            </div>
          )}
        </div>

        {/* ── Status messages ──────────────────────────────────── */}
        {success && (
          <div className="px-4 py-3 bg-emerald-50 border border-emerald-200 rounded-lg text-emerald-700 text-sm">
            {success}
          </div>
        )}
        {error && (
          <div className="px-4 py-3 bg-red-50 border border-red-200 rounded-lg text-red-700 text-sm">
            <span className="font-semibold">Error: </span>{error}
          </div>
        )}

        {/* ── Document list ────────────────────────────────────── */}
        <div className="bg-white rounded-xl border border-slate-200 overflow-hidden">
          <div className="flex items-center justify-between px-4 py-3 border-b border-slate-100">
            <div className="flex items-center gap-2 text-sm font-medium text-slate-700">
              <Database className="w-4 h-4 text-slate-400" />
              Collection: <span className="font-mono text-xs text-violet-600">{collection || '—'}</span>
            </div>
            <button
              onClick={load}
              disabled={loading}
              className="flex items-center gap-1.5 text-xs text-slate-500 hover:text-slate-700 disabled:opacity-50"
            >
              <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
              Refresh
            </button>
          </div>

          {loading ? (
            <div className="px-4 py-8 text-center text-sm text-slate-400">Loading…</div>
          ) : documents.length === 0 ? (
            <div className="px-4 py-8 text-center text-sm text-slate-400">
              No documents uploaded yet.
            </div>
          ) : (
            <ul className="divide-y divide-slate-100">
              {documents.map((doc) => (
                <li key={doc.source} className="flex items-center justify-between px-4 py-3">
                  <div className="flex items-center gap-3 min-w-0">
                    <FileText className="w-4 h-4 text-slate-400 flex-shrink-0" />
                    <span className="text-sm text-slate-700 truncate">{doc.source}</span>
                  </div>
                  <span className="text-xs text-slate-400 flex-shrink-0 ml-3">
                    {doc.chunks} chunk{doc.chunks === 1 ? '' : 's'}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>

      </div>
    </div>
  )
}
