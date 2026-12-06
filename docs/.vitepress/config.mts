import { readFileSync } from 'node:fs'
import { defineConfig } from 'vitepress'

// Page files: markup with a <script lang="python"> header.
const vukaHTML = JSON.parse(readFileSync(new URL('./vuka-html.tmLanguage.json', import.meta.url), 'utf8'))

// The Go docs, one site of the same family.
const vukaSite = 'https://vuka-lang.github.io'

export default defineConfig({
  title: 'vuka for Python',
  description: 'Live pages from Python, served by a Go engine: plain Python, engine speed.',
  base: '/python/',
  lastUpdated: true,
  cleanUrls: true,
  srcExclude: ['_parts/**'], // pieces other pages import
  head: [
    ['link', { rel: 'icon', type: 'image/svg+xml', href: '/python/logo.svg' }],
    ['link', { rel: 'preconnect', href: 'https://fonts.googleapis.com' }],
    ['link', { rel: 'preconnect', href: 'https://fonts.gstatic.com', crossorigin: '' }],
    ['link', { rel: 'stylesheet', href: 'https://fonts.googleapis.com/css2?family=IBM+Plex+Sans:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500;600&display=swap' }],
    ['meta', { property: 'og:type', content: 'website' }],
    ['meta', { property: 'og:title', content: 'vuka for Python' }],
    ['meta', { property: 'og:description', content: 'Live pages from Python, served by a Go engine: plain Python, engine speed.' }],
    ['meta', { property: 'og:url', content: 'https://vuka-lang.github.io/python/' }],
    ['meta', { property: 'og:image', content: 'https://vuka-lang.github.io/python/logo.svg' }],
    ['meta', { name: 'twitter:card', content: 'summary' }],
    ['meta', { name: 'theme-color', content: '#b2451a' }],
  ],
  markdown: {
    toc: { level: [2, 3] },
    languages: ['python', 'html', 'go', 'toml', 'ini', 'css', 'typescript', 'dockerfile', { ...vukaHTML, name: 'vuka-html', embeddedLangs: ['html', 'python', 'go'] }],
  },
  themeConfig: {
    logo: '/logo.svg',
    siteTitle: 'vuka for Python',
    nav: [
      { text: 'Guide', link: '/guide/getting-started' },
      { text: 'Reference', link: '/reference/' },
      { text: 'Changelog', link: 'https://github.com/vuka-lang/python/blob/main/CHANGELOG.md' },
      {
        text: 'vuka',
        items: [
          { text: 'vuka for Go', link: vukaSite + '/' },
          { text: 'The ui kit', link: vukaSite + '/ui/components' },
          { text: 'Error codes', link: vukaSite + '/errors/' },
          { text: 'The vuka command', link: vukaSite + '/tools/cli' },
        ],
      },
    ],
    outline: { level: [2, 3], label: 'On this page' },
    sidebar: [
      {
        text: 'Start',
        items: [
          { text: 'Introduction', link: '/' },
          { text: 'Getting Started', link: '/guide/getting-started' },
          { text: 'How It Works', link: '/guide/how-it-works' },
        ],
      },
      {
        text: 'Build Pages',
        items: [
          { text: 'Pages and Live State', link: '/guide/pages' },
          { text: 'Layouts and Template Variables', link: '/guide/layouts' },
          { text: 'Forms', link: '/guide/forms' },
          { text: 'Components and the ui Kit', link: '/guide/components' },
          { text: 'Deferred Loading', link: '/guide/deferred' },
          { text: 'Streams, Presence and Uploads', link: '/guide/streams' },
          { text: 'Styles and Static Files', link: '/guide/assets' },
        ],
      },
      {
        text: 'Data and Services',
        items: [
          { text: 'Services', link: '/guide/services' },
          { text: 'Databases', link: '/guide/databases' },
          { text: 'Sessions, Users and Sign-in', link: '/guide/users' },
          { text: 'APIs', link: '/guide/apis' },
          { text: 'GraphQL', link: '/guide/graphql' },
          { text: 'Rate Limits', link: '/guide/limits' },
          { text: 'Crons', link: '/guide/crons' },
          { text: 'Background Jobs', link: '/guide/jobs' },
        ],
      },
      {
        text: 'Run and Ship',
        items: [
          { text: 'Performance', link: '/guide/performance' },
          { text: 'Configuration', link: '/guide/configuration' },
          { text: 'Errors and Debugging', link: '/guide/errors' },
          { text: 'Testing', link: '/guide/testing' },
          { text: 'Building and Deploying', link: '/guide/deploying' },
          { text: 'The vuka Command', link: '/guide/cli' },
        ],
      },
      {
        text: 'Reference',
        items: [
          { text: 'The vuka Package', link: '/reference/' },
          { text: 'Limits of This Version', link: '/reference/limits' },
          { text: 'vuka for Go', link: vukaSite + '/' },
        ],
      },
    ],
    socialLinks: [{ icon: 'github', link: 'https://github.com/vuka-lang/python' }],
    editLink: {
      pattern: 'https://github.com/vuka-lang/python/edit/main/docs/:path',
      text: 'Edit this page on GitHub',
    },
    search: { provider: 'local' },
    footer: {
      message:
        'Released under the MIT License. The vuka engine and compiler are written in <a href="https://go.dev">Go</a>. Part of the <a href="https://vuka-lang.github.io/">vuka</a> project.',
    },
  },
})
