# Styles and Static Files

An app's look comes from two places: one stylesheet, built for you and
linked from every page, and a `public/` folder of files served as they
are — images, fonts, icons, `robots.txt`.

## The stylesheet

A stylesheet beside the script — `app.css`, else `styles/app.css` — is the
app's. There is nothing to register: the SDK builds it at startup and the
engine links it from every page's `<head>`.

```css
/* app.css */
@import "tailwindcss";
```

With that one line, every Tailwind class your pages use is available.

### Tailwind

A stylesheet that imports `tailwindcss` is compiled by the Tailwind CLI.
The build scans the files that can hold class names — pages, layouts,
components and the project's Python files — and leaves out hidden
folders, virtualenvs, `node_modules` and `__pycache__`.

The SDK finds Tailwind in one of two places:

- `tailwindcss` on `PATH` — `brew install tailwindcss`, or Tailwind's
  standalone binary. Neither Node nor npm is needed this way.
- `node_modules/.bin/tailwindcss` in the project, when you install it
  with npm.

A stylesheet without the import is plain CSS, copied as it is, and needs
no Tailwind at all. `vuka doctor` reports whether Tailwind is found when
`app.css` needs it ([The vuka command](/guide/cli)).

### When it builds

- **At startup**, once, minified outside development. A failed build
  stops the app with status 1, as a compile error does.
- **In production**, pages link `/_vuka/app.css?v=<content tag>`, served
  as immutable: browsers cache it until its content changes.
- **In development**, pages inline the stylesheet, and the dev loop
  builds it again whenever the stylesheet (or a `.css` beside it or in
  `styles/`), a page, a layout or a module changes. Open pages swap in
  the new styles without a reload, and the engine isn't restarted. A
  failed build prints its error and the last good stylesheet stays.

The built file lives in `.vuka/css/app.css`, which is git-ignored.
`python app.py build` builds it ahead of time, so the server you deploy
to needs no Tailwind ([Building and deploying](/guide/deploying)).

## Static files: `public/`

A `public/` folder beside `pages/` holds files served at the site's root:
`public/logo.svg` is `/logo.svg`.

```html
<img src="/logo.svg" alt="Logo" />
```

The engine serves them with care for caching and safety:

- **Caching.** Each file is sent with its content type and an ETag, and
  revalidated on each use. A file whose name carries a content hash
  (`logo.3f9a1c2b.svg`) is cached for good (`immutable`).
- **Folders** serve their `index.html`, never a listing.
- **Refused paths.** Dotfiles (except under `.well-known/`) and paths
  leading out of the folder are 404s.
- **Routes win.** A page or an endpoint at the same path is served
  instead of the file.
- **Always current.** Each request reads the file as it is, so an edited
  or added file is served at once, in development or not. The dev loop
  watches nothing in `public/` and restarts nothing for it.

Files the stylesheet's `url()`s name belong here too: `url(/fonts/inter.woff2)`
is `public/fonts/inter.woff2`.
