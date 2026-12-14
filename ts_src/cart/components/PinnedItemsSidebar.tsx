import * as React from "react";
import {useEffect, useRef, useState} from "react";

import {IPinnedItem} from "../interfaces";

interface IPinnedItemsSidebarProps {
    items: IPinnedItem[]
    canAdd: boolean
    onAdd: (itemID: number) => void
    searchUrl: string
    onAddAny: (itemID: number) => void
    onSetPinned: (itemID: number, pinned: boolean) => void
}

const NARROW_QUERY = "(max-width: 767px)"
const SEARCH_DELAY_MS = 250

const useIsNarrow = (): boolean => {
    const [narrow, setNarrow] = useState<boolean>(
        typeof window !== "undefined" && window.matchMedia(NARROW_QUERY).matches
    )
    useEffect(() => {
        const media = window.matchMedia(NARROW_QUERY)
        const listener = (event: MediaQueryListEvent) => setNarrow(event.matches)
        setNarrow(media.matches)
        media.addEventListener("change", listener)
        return () => media.removeEventListener("change", listener)
    }, [])
    return narrow
}

const PinnedItemsSidebar: React.FunctionComponent<IPinnedItemsSidebarProps> = (props): JSX.Element => {
    const narrow = useIsNarrow()
    const [collapsed, setCollapsed] = useState<boolean>(true)
    const [query, setQuery] = useState<string>("")
    const [results, setResults] = useState<IPinnedItem[]>([])
    const [searching, setSearching] = useState<boolean>(false)
    const [searchError, setSearchError] = useState<boolean>(false)
    const latestSearch = useRef<number>(0)

    // Debounced search across all of the partner's items, ignoring out-of-order responses
    useEffect(() => {
        const trimmed = query.trim()
        const searchID = ++latestSearch.current
        if (!trimmed) {
            setResults([])
            setSearching(false)
            setSearchError(false)
            return
        }
        setSearching(true)
        const timer = window.setTimeout(() => {
            fetch(`${props.searchUrl}?q=${encodeURIComponent(trimmed)}`)
                .then((response) => {
                    if (!response.ok) throw new Error("Search failed")
                    return response.json()
                })
                .then((data) => {
                    if (searchID !== latestSearch.current) return
                    setResults(data.results as IPinnedItem[])
                    setSearchError(false)
                    setSearching(false)
                })
                .catch(() => {
                    if (searchID !== latestSearch.current) return
                    setResults([])
                    setSearchError(true)
                    setSearching(false)
                })
        }, SEARCH_DELAY_MS)
        return () => window.clearTimeout(timer)
    }, [query, props.searchUrl])

    const pinnedIDs = new Set(props.items.map((item) => item.id))

    const toggle = () => setCollapsed(!collapsed)

    const showBody = !collapsed

    return (
        <aside id="pos-pinned-items"
               style={{
                   flex: collapsed ? "0 0 0" : (narrow ? "1 1 100%" : "0 0 14rem"),
                   minWidth: collapsed ? 0 : undefined,
                   marginLeft: collapsed || narrow ? 0 : "1rem",
                   order: narrow ? -1 : 0,
               }}>
            <button type="button"
                    className="btn btn-secondary"
                    aria-expanded={!collapsed}
                    aria-controls="pos-pinned-items-list"
                    aria-label={collapsed ? `Show pinned items (${props.items.length})` : undefined}
                    title={collapsed ? "Show pinned items" : undefined}
                    style={collapsed ? {
                        position: "fixed",
                        right: 0,
                        top: "50%",
                        transform: "translateY(-50%)",
                        zIndex: 1050,
                        borderTopRightRadius: 0,
                        borderBottomRightRadius: 0,
                    } : undefined}
                    onClick={toggle}>
                {collapsed ? (
                    <svg xmlns="http://www.w3.org/2000/svg" className="h-6 w-6" fill="none"
                         viewBox="0 0 24 24" stroke="currentColor" aria-hidden="true">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth="2"
                              d="M4 5h16v14H4zM9 5v14"/>
                    </svg>
                ) : `Hide Pinned Items (${props.items.length})`}
            </button>
            {showBody && (
                <div id="pos-pinned-items-list" style={{marginTop: "0.5rem"}}>
                    <input type="search"
                           id="pos-item-search"
                           className="form-control"
                           style={{width: "100%", marginBottom: "0.5rem"}}
                           placeholder="Search all items"
                           aria-label="Search all items"
                           value={query}
                           onChange={(event) => setQuery(event.target.value)}/>
                    {query.trim() !== "" && (
                        <div id="pos-item-search-results" style={{marginBottom: "1rem"}}>
                            {searchError ? (
                                <p>Search failed. Please try again.</p>
                            ) : searching ? (
                                <p>Searching...</p>
                            ) : results.length === 0 ? (
                                <p>No items found.</p>
                            ) : (
                                <ul style={{listStyle: "none", padding: 0, margin: 0}}>
                                    {results.map((item) => {
                                        const isPinned = pinnedIDs.has(item.id)
                                        return (
                                            <li key={item.id} style={{marginBottom: "0.5rem"}}>
                                                <div>{item.name} (${item.price.toFixed(2)})</div>
                                                <button type="button"
                                                        className="btn btn-secondary"
                                                        disabled={!props.canAdd}
                                                        onClick={() => props.onAddAny(item.id)}>
                                                    Add to cart
                                                </button>
                                                {" "}
                                                <button type="button"
                                                        className="btn btn-secondary"
                                                        onClick={() => props.onSetPinned(item.id, !isPinned)}>
                                                    {isPinned ? "Unpin" : "Pin"}
                                                </button>
                                            </li>
                                        )
                                    })}
                                </ul>
                            )}
                        </div>
                    )}
                    {props.items.length === 0 ? (
                        <p>No items are pinned. Enable "Pin at POS" on an item to show it here.</p>
                    ) : (
                        <ul style={{listStyle: "none", padding: 0, margin: 0}}>
                            {props.items.map((item) => (
                                <li key={item.id} style={{marginBottom: "0.5rem"}}>
                                    <button type="button"
                                            className="btn btn-secondary"
                                            style={{width: "100%", textAlign: "left"}}
                                            disabled={!props.canAdd}
                                            onClick={() => props.onAdd(item.id)}>
                                        {item.name} (${item.price.toFixed(2)})
                                    </button>
                                </li>
                            ))}
                        </ul>
                    )}
                </div>
            )}
        </aside>
    )
}

export default PinnedItemsSidebar
