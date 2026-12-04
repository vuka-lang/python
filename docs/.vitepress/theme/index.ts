import DefaultTheme from 'vitepress/theme'
import { h } from 'vue'
import Counter from '../../_parts/counter.md'
import PipInstall from './PipInstall.vue'
import HomeFeatures from './HomeFeatures.vue'
import './custom.css'

// The home page's hero shows a whole page file where the logo would be,
// and the one-line install under the buttons.
export default {
  extends: DefaultTheme,
  Layout() {
    return h(DefaultTheme.Layout, null, {
      'home-hero-image': () => h('div', { class: 'vp-doc vk-hero-code' }, [h(Counter)]),
      'home-hero-actions-after': () => h(PipInstall),
    })
  },
  enhanceApp({ app }) {
    app.component('HomeFeatures', HomeFeatures)
  },
}
