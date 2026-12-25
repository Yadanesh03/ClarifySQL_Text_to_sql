import { useEffect, useRef } from 'react'

// For messages that can appear below the visible part of the page. CSS keeps them clear of the question field.
export function useScrollIntoView() {
  const element = useRef(null)
  useEffect(() => { element.current.scrollIntoView({ behavior: 'smooth', block: 'nearest' }) }, [])
  return element
}
