<script setup lang="ts">
// The home page's features grid: what the guide covers, one card each.
// Icons are inline SVG (Lucide outlines), colored by the brand token.
import { withBase } from 'vitepress'

const features = [
  {
    title: 'Pages',
    link: '/guide/pages',
    icon: 'layers',
    text: 'A class and markup in one file. Fields are state, public methods are events, vuka.Url fields come from the URL.',
  },
  {
    title: 'Forms',
    link: '/guide/forms',
    icon: 'check',
    text: 'Dataclasses. The engine validates them as the visitor types and runs your submit handler only with valid values.',
  },
  {
    title: 'Services',
    link: '/guide/services',
    icon: 'package',
    text: 'Injected by annotation: a database pool, an API client, your own classes.',
  },
  {
    title: 'Databases',
    link: '/guide/databases',
    icon: 'database',
    text: "SQLite, PostgreSQL and MySQL through Python's own drivers, a transaction per call, Alembic for migrations.",
  },
  {
    title: 'Users',
    link: '/guide/users',
    icon: 'users',
    text: 'Sessions, sign-in, permissions and guards, with the engine holding the cookie.',
  },
  {
    title: 'APIs',
    link: '/guide/apis',
    icon: 'braces',
    text: 'JSON endpoints beside the pages, bearer tokens, JWTs and CORS.',
  },
  {
    title: 'Crons',
    link: '/guide/crons',
    icon: 'clock',
    text: 'Scheduled work on the engine’s clock, one run per tick across replicas.',
  },
  {
    title: 'Testing',
    link: '/guide/testing',
    icon: 'flask',
    text: 'vuka.testing runs your pages against the real engine, clicks included.',
  },
]
</script>

<template>
  <div class="vk-features">
    <a v-for="f in features" :key="f.title" class="vk-feature" :href="withBase(f.link)">
      <span class="vk-feature-head">
        <svg v-if="f.icon === 'layers'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z" />
          <path d="m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65" />
          <path d="m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65" />
        </svg>
        <svg v-else-if="f.icon === 'check'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M21 10.5V19a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h12.5" />
          <path d="m9 11 3 3L22 4" />
        </svg>
        <svg v-else-if="f.icon === 'package'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z" />
          <path d="M3.3 7 12 12l8.7-5" />
          <path d="M12 22V12" />
        </svg>
        <svg v-else-if="f.icon === 'database'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <ellipse cx="12" cy="5" rx="9" ry="3" />
          <path d="M3 5v14a9 3 0 0 0 18 0V5" />
          <path d="M3 12a9 3 0 0 0 18 0" />
        </svg>
        <svg v-else-if="f.icon === 'users'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" />
          <circle cx="9" cy="7" r="4" />
          <path d="M22 21v-2a4 4 0 0 0-3-3.87" />
          <path d="M16 3.13a4 4 0 0 1 0 7.75" />
        </svg>
        <svg v-else-if="f.icon === 'braces'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M8 3H7a2 2 0 0 0-2 2v5a2 2 0 0 1-2 2 2 2 0 0 1 2 2v5c0 1.1.9 2 2 2h1" />
          <path d="M16 21h1a2 2 0 0 0 2-2v-5c0-1.1.9-2 2-2a2 2 0 0 1-2-2V5a2 2 0 0 0-2-2h-1" />
        </svg>
        <svg v-else-if="f.icon === 'clock'" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <circle cx="12" cy="12" r="10" />
          <polyline points="12 6 12 12 16 14" />
        </svg>
        <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M10 2v7.527a2 2 0 0 1-.211.896L4.72 20.55a1 1 0 0 0 .9 1.45h12.76a1 1 0 0 0 .9-1.45l-5.069-10.127A2 2 0 0 1 14 9.527V2" />
          <path d="M8.5 2h7" />
          <path d="M7 16h10" />
        </svg>
        <strong>{{ f.title }}</strong>
      </span>
      <p>{{ f.text }}</p>
    </a>
  </div>
</template>
