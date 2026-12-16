// 正文、公式和配图都在静态页面中。这里仅增强目录、读图和复制操作。
const links = [...document.querySelectorAll('.toc a')]
const sections = links.map((a) => document.querySelector(a.hash))
function updateToc() {
  let active = 0
  sections.forEach((element, index) => {
    if (element.getBoundingClientRect().top <= 65) active = index
  })
  if (window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2)
    active = links.length - 1
  for (const [index, a] of links.entries()) {
    if (index === active) a.setAttribute('aria-current', 'location')
    else a.removeAttribute('aria-current')
  }
}
window.addEventListener('scroll', updateToc, { passive: true })
window.addEventListener('load', updateToc)
const dialog = document.querySelector('dialog')
const preview = dialog.querySelector('img')
for (const a of document.querySelectorAll('figure a')) {
  a.addEventListener('click', (event) => {
    if (event.ctrlKey || event.metaKey || event.shiftKey) return
    event.preventDefault()
    preview.src = a.href
    preview.alt = a.querySelector('img').alt
    preview.classList.remove('full')
    dialog.showModal()
    dialog.scrollTo(0, 0)
  })
}
dialog.addEventListener('click', (event) => {
  if (event.target === preview) preview.classList.toggle('full')
  else dialog.close()
})
for (const button of document.querySelectorAll('details button')) {
  button.addEventListener('click', async () => {
    const code = button.parentElement.querySelector('code')
    try {
      await navigator.clipboard.writeText(code.textContent)
      button.textContent = '已复制'
    } catch {
      window.getSelection().selectAllChildren(code)
      button.textContent = '已选中，请复制'
    }
    setTimeout(() => (button.textContent = '复制代码'), 2000)
  })
}
