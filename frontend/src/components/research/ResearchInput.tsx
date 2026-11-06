/**
 * ResearchInput.tsx — Topic input bar at the top of the research view.
 *
 * Contains:
 *   - Text input for the research topic
 *   - "Force web search" and "Force refresh" toggle switches
 *   - Research button (shows a spinner while running)
 *   - A small "||" (pause) stop button inside the input while research is running
 *   - Clear button
 *
 * The Enter key also submits (same UX as a search bar).
 */

import { Loader2, Pause, Search, X } from 'lucide-react'
import { useState } from 'react'
import { Button } from '../ui/button'
import { Input } from '../ui/input'
import { Switch } from '../ui/switch'

interface ResearchInputProps {
  isResearching: boolean
  onSubmit: (topic: string, useWebSearch: boolean | null, forceRefresh: boolean) => void
  onStop: () => void
  onClear: () => void
}

export function ResearchInput({ isResearching, onSubmit, onStop, onClear }: ResearchInputProps) {
  const [topic, setTopic] = useState('')
  const [forceWebSearch, setForceWebSearch] = useState(true)
  const [forceRefresh, setForceRefresh] = useState(false)

  const handleSubmit = () => {
    const trimmed = topic.trim()
    if (!trimmed || isResearching) return
    // null = let agent decide; true = force web search
    onSubmit(trimmed, forceWebSearch ? true : null, forceRefresh)
  }

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') handleSubmit()
  }

  const handleClear = () => {
    setTopic('')
    onClear()
  }

  return (
    <div className="px-4 py-3 bg-white border-b border-slate-200 flex-shrink-0">
      <div className="max-w-screen-2xl mx-auto flex items-center gap-3">

        {/* Topic text input */}
        <div className="flex-1 relative">
          <Input
            value={topic}
            onChange={e => setTopic(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="Enter a research topic... e.g. 'Impact of AI on healthcare in 2025'"
            disabled={isResearching}
            className="pr-8"
          />
          {/* Stop button inside input — small "||" pause symbol (shown while researching) */}
          {isResearching && (
            <button
              onClick={onStop}
              title="Stop research"
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-red-500 hover:text-red-700"
            >
              <Pause className="w-4 h-4" />
            </button>
          )}

          {/* Clear X button inside input */}
          {topic && !isResearching && (
            <button
              onClick={() => setTopic('')}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-600"
            >
              <X className="w-4 h-4" />
            </button>
          )}
        </div>

        {/* Force web search toggle */}
        <Switch
          id="force-web-search"
          checked={forceWebSearch}
          onCheckedChange={setForceWebSearch}
          label="Force web search"
          disabled={isResearching}
        />

        {/* Force refresh toggle */}
        <Switch
          id="force-refresh"
          checked={forceRefresh}
          onCheckedChange={setForceRefresh}
          label="Force refresh"
          disabled={isResearching}
        />

        {/* Research button — disabled while a research run is active */}
        <Button
          variant="primary"
          size="md"
          onClick={handleSubmit}
          disabled={isResearching || !topic.trim()}
          className="min-w-[120px]"
        >
          {isResearching ? (
            <>
              <Loader2 className="w-4 h-4 animate-spin" />
              Researching...
            </>
          ) : (
            <>
              <Search className="w-4 h-4" />
              Research
            </>
          )}
        </Button>

        {/* Clear button — only shown when not researching */}
        {!isResearching && (
          <Button variant="ghost" size="md" onClick={handleClear}>
            Clear
          </Button>
        )}

      </div>
    </div>
  )
}
