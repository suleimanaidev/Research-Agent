/**
 * constants.ts — Static configuration values shared across components.
 *
 * NODE_CONFIG maps each LangGraph node name to its display properties:
 *   color  — the left-border colour in the thinking panel
 *   label  — the short name shown in the node header
 *   Icon   — the Lucide React icon component
 *
 * These colours match the original app.js NODE_CONFIG.
 */

import {
  BookOpen,
  Brain,
  FileDown,
  Globe,
  GraduationCap,
  Map,
  PenLine,
  ShieldCheck,
  Sparkles,
} from 'lucide-react'
import type { NodeConfig, NodeName } from './types'

export const NODE_CONFIG: Record<NodeName, NodeConfig> = {
  validate_topic: {
    color: '#a78bfa',   // violet
    label: 'Validate',
    Icon: ShieldCheck,
  },
  analyze_query: {
    color: '#818cf8',   // indigo
    label: 'Analyze',
    Icon: Brain,
  },
  decide_search_strategy: {
    color: '#22d3ee',   // cyan
    label: 'Strategy',
    Icon: Map,
  },
  web_search: {
    color: '#34d399',   // emerald
    label: 'Web Search',
    Icon: Globe,
  },
  scholarly_search: {
    color: '#fbbf24',   // amber
    label: 'Academic',
    Icon: GraduationCap,
  },
  kb_search: {
    color: '#fb923c',   // orange
    label: 'Knowledge Base',
    Icon: BookOpen,
  },
  synthesize: {
    color: '#f87171',   // red
    label: 'Synthesize',
    Icon: PenLine,
  },
  refine_report: {
    color: '#f472b6',   // pink
    label: 'Refine',
    Icon: Sparkles,
  },
  export_report: {
    color: '#2dd4bf',   // teal
    label: 'Export',
    Icon: FileDown,
  },
}
