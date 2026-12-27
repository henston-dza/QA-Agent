/** Opens a page of the tested website. The address comes from that website, so nothing but a web address becomes a link. */
export default function PageLink({ url, className = '', children }) {
  if (!/^https?:\/\//i.test(url || '')) return <span className={className || undefined}>{children}</span>
  return <a className={className ? `link ${className}` : 'link'} href={url} target="_blank" rel="noreferrer">{children}</a>
}
