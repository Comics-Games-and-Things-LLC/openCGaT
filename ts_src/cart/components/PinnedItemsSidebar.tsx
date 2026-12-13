import * as React from "react";
import {useEffect, useState} from "react";

import {IPinnedItem} from "../interfaces";

interface IPinnedItemsSidebarProps {
    items: IPinnedItem[]
    canAdd: boolean
    onAdd: (itemID: number) => void
}

const NARROW_QUERY = "(max-width: 767px)"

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
    const [collapsed, setCollapsed] = useState<boolean>(narrow)

    // Collapse by default when the screen becomes narrow, expand when it becomes wide again.
    useEffect(() => {
        setCollapsed(narrow)
    }, [narrow])

    const toggle = () => setCollapsed(!collapsed)

    // On wide screens the sidebar is always shown and cannot be collapsed.
    const showBody = !narrow || !collapsed

    return (
        <aside id="pos-pinned-items"
               style={{
                   flex: narrow ? "1 1 100%" : "0 0 14rem",
                   minWidth: 0,
                   marginLeft: narrow ? 0 : "1rem",
                   order: narrow ? -1 : 0,
               }}>
            {narrow && (
                <button type="button"
                        className="btn btn-secondary"
                        aria-expanded={!collapsed}
                        aria-controls="pos-pinned-items-list"
                        onClick={toggle}>
                    {collapsed ? "Show" : "Hide"} Pinned Items ({props.items.length})
                </button>
            )}
            {showBody && (
                <div id="pos-pinned-items-list">
                    {!narrow && <h3>Pinned Items</h3>}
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
