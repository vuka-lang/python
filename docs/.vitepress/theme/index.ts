import DefaultTheme from 'vitepress/theme'
import { h } from 'vue'
import Counter from '../../_parts/counter.md'
import './custom.css'

// The home page's hero shows a whole page file where the logo would be.
export default {
  extends: DefaultTheme,
  Layout() {
    return h(DefaultTheme.Layout, null, {
      'home-hero-image': () => h('div', { class: 'vp-doc vk-hero-code' }, [h(Counter)]),
    })
  },
}
