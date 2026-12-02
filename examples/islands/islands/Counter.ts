// A browser component: the engine renders where it goes, the browser
// mounts it there. Its props are the page's state; onPick calls the page.
interface Props {
  count: number
  label: string
  onPick?: (choice: { day: string; count: number }) => void
}

export function mount(el: HTMLElement, props: Props) {
  let current = props
  let local = 0
  const button = document.createElement("button")
  button.className = "island"
  const show = () => {
    button.textContent = `${current.label}: ${current.count} (+${local} here)`
  }
  button.addEventListener("click", () => {
    local++
    show()
    current.onPick?.({ day: "mon", count: current.count })
  })
  el.replaceChildren(button)
  show()
  return {
    // a re-render's new props: the component keeps its own state (local)
    update(next: Props) {
      current = next
      show()
    },
    unmount() {},
  }
}
