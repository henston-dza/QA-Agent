// Runs before the first paint. It is a file of its own because the server allows no scripts inside the page.
;(function () {
  try {
    var choice = localStorage.getItem('theme')
    if (choice === 'light' || (choice === 'system' && matchMedia('(prefers-color-scheme: light)').matches)) document.documentElement.dataset.theme = 'light'
  } catch (error) {}
  // The page never waits for a font that a script has added: without a connection it uses the font of the system.
  var font = document.createElement('link')
  font.rel = 'stylesheet'
  font.referrerPolicy = 'no-referrer'
  font.href = 'https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600&display=swap'
  document.head.appendChild(font)
})()
