import { createContext, useContext, useEffect, useMemo, useState } from 'react'
import { PRODUCT_NAME } from '../brand/Logo'

const PageContext = createContext({ crumbs: [], setCrumbs: () => {} })

export function PageProvider({ children }) {
  const [crumbs, setCrumbs] = useState([])
  const value = useMemo(() => ({ crumbs, setCrumbs }), [crumbs])
  return <PageContext.Provider value={value}>{children}</PageContext.Provider>
}

export const useCrumbs = () => useContext(PageContext).crumbs

/** Heading of a page. Also names the browser tab and fills the breadcrumbs: ``parents`` are ``[label, address]``. */
export function PageHeader({ title, description, actions, parents = [], meta, name = typeof title === 'string' ? title : '' }) {
  const { setCrumbs } = useContext(PageContext)
  const trail = JSON.stringify([...parents, [name, '']])
  useEffect(() => {
    document.title = name ? `${name} · ${PRODUCT_NAME}` : PRODUCT_NAME
    setCrumbs(JSON.parse(trail))
  }, [name, trail, setCrumbs])

  return (
    <header className="page-head">
      <div className="page-titles">
        <h1>{title}</h1>
        {description && <p className="page-description">{description}</p>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
      {meta && <div className="page-meta">{meta}</div>}
    </header>
  )
}
