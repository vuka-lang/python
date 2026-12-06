# The vuka Package

[[toc]]

Every public name of `vuka` and its modules, one line each, with a link to
where the guide explains it. `import vuka` is all a page needs; the
database, cache, config, tokens and testing modules are reached as
`vuka.db`, `vuka.cache` and so on.

## Pages

| name | what it is |
|---|---|
| `@vuka.live(path=None, *, key=None, subscribe=None, layout=…, guards=(), title=None, crumbs=(), cache=None, load=None, name=None, limit=None)` | declares a page's class: its route, broadcast key, topics, layout chain, guards, title, cache, engine-run reads, route name and rate limit ([Pages](/guide/pages#files-and-routes)) |
| `vuka.Live` | the base class of a page; its annotated fields are state, its public methods events ([Fields](/guide/pages#fields), [Events](/guide/pages#events)) |
| `vuka.Url[T]` | a field bound from the URL: a path parameter of its name, else a query parameter; `vuka.Url("other")[T]` names another ([URL fields](/guide/pages#url-fields-vuka-url-t)) |
| `vuka.State[T]` | a signal: state the browser keeps and changes without calling Python ([Signals](/guide/pages#browser-state-signals)) |
| `vuka.Bind[T]`, `vuka.Bind(default, debounce=…)` | a field the page's inputs write through `bind:value={…}`, in the engine ([Bound inputs](/guide/pages#bound-inputs-vuka-bind)) |
| `vuka.Html` | a `str` of trusted markup, written into the page unescaped ([Trusted markup](/guide/pages#trusted-markup-vuka-html)) |
| `vuka.Deferred[T]` | a field loaded after the page renders, in the group of its own name ([Deferred fields](/guide/deferred#deferred-fields)) |
| `vuka.defer(group)` | `Annotated[T, vuka.defer("g")]`: a deferred field in a named group ([Deferred fields](/guide/deferred#deferred-fields)) |
| `@vuka.loads(group, *, when="mount")` | marks a deferred group's loader; `when="visible"` waits for it to scroll near ([Loaders](/guide/deferred#loaders)) |
| `vuka.Stream[T]`, `vuka.Stream(key=…, limit=…, trim=…)[T]` | rows the browser keeps, changed by `insert`, `prepend`, `insert_at`, `delete`, `reset`, `limit` ([Streams](/guide/streams#streams)) |
| `vuka.Presence(topic)`, `vuka.Presence(field=…)` | a field listing a topic's members, filled by the engine ([Presence](/guide/streams#presence)) |
| `vuka.Upload`, `vuka.Upload(accept=…, max_size=…, max_entries=…)` | a field taking files, streamed into the engine's store ([Uploads](/guide/streams#uploads)) |
| `vuka.UploadedFile` | a received file: `name`, `size`, `type`, `read()`, `open()`, `chunks()` ([Reading the files](/guide/streams#reading-the-files)) |
| `vuka.UploadError` | raised reading a file outside its event or after it was consumed ([Uploads](/guide/streams#each-file-is-consumed-once)) |
| `vuka.publish(topic, data=None, *, timeout=10)` | broadcasts to every page subscribed to `topic` ([Broadcasts](/guide/pages#broadcasts)) |
| `vuka.url(name, *args, **params)` | the path of a named route, with the mount prefix; `vuka.url_path` leaves the prefix out ([Linking by name](/guide/pages#linking-by-name)) |
| `vuka.url_path(name, *args, **params)` | the same, without the prefix of the request being served ([Linking by name](/guide/pages#linking-by-name)) |
| `vuka.context_processor(func=None, name=None, *, personal=None)` | a template variable every page, layout and component reads by name ([Template variables](/guide/layouts#template-variables)) |
| `vuka.refresh(*names)` | recomputes template variables after an event ([Refreshing](/guide/layouts#refreshing-after-an-event)) |
| `vuka.flash(text, level="info")` | a message the visitor's next rendered page shows once, read as `messages` ([Flash messages](/guide/errors#flash-messages)) |

A page instance also has methods for its handlers:
`self.subscribe(topic, …)`, `self.navigate(url, replace=False)`,
`self.patch(url)`, `self.push_event(name, detail)`,
`self.track(topic, key, **meta)`, `self.untrack(topic)` and
`self.reread(*names)` ([Lifecycle](/guide/pages#lifecycle),
[Moving the page](/guide/pages#moving-the-page-from-a-handler),
[Presence](/guide/streams#presence),
[Engine-run reads](/guide/databases#engine-run-reads)).

The optional methods a page may define: `mount`, `update`, `info(topic,
data)`, `on_change(changed)`, `presence_diff(topic, joins, leaves)` and
`title()` ([Lifecycle](/guide/pages#lifecycle)).

## Forms

| name | what it is |
|---|---|
| `vuka.Form[T]` | a page field holding a form whose fields are the dataclass `T`'s ([Forms](/guide/forms)) |
| `vuka.field(*, default=…, label=…, help=…, placeholder=…, widget=…, autocomplete=…, validate=…, msg=…, choices=…, depends=…)` | a form field: its words, control, rules and choices ([Declaring fields](/guide/forms#declaring-fields)) |
| `vuka.FormState` | what `self.<form>` is in a handler: `values`, `dirty`, `errors`, `valid`, `load()`, `reset()`… ([The form in handlers](/guide/forms#the-form-in-handlers-and-templates)) |
| `vuka.Invalid(**errors)` | raised (or returned) by a submit handler: field errors, `_` for the form's own ([Errors only your code can find](/guide/forms#errors-only-your-code-can-find)) |
| `vuka.configure_forms(*, messages=None, mark_required=False, required_attr=False, browser_checks=False)` | app-wide form rendering and the message catalogue by language ([Messages](/guide/forms#messages-and-languages)) |

## Services and settings

| name | what it is |
|---|---|
| `@vuka.provide(func=None, *, scope="singleton", eager=False)` | a provider: the function's return annotation names the type it gives handlers ([Services](/guide/services)) |
| `vuka.Context` | the call being served: `session`, `url`, `params`, `call`, `event`, `dev`, `visitor`, `user`, `uploads()`, `flash()` ([vuka.Context](/guide/services#vuka-context)) |
| `vuka.override(Type, value_or_factory)` | replaces a provided type in tests, as a context manager or decorator ([Replacing a service](/guide/services#replacing-a-service-in-tests)) |
| `vuka.config.section(name, cls)` | declares the table `[name]` of `vuka.toml`, decoded into a dataclass; `.get()` reads it ([Your own settings](/guide/configuration#your-own-settings-sections)) |
| `vuka.config.Section` | the handle `section` returns ([Your own settings](/guide/configuration#your-own-settings-sections)) |
| `vuka.config.get(key, default=None, *, type=None)` | one key, converted to the default's type ([Your own settings](/guide/configuration#your-own-settings-sections)) |
| `vuka.run(pages="pages", *, addr=None, dev=None, name=None, workers=None, processes=None)` | serves the app; `python app.py build` builds it instead ([Running](/guide/configuration#running-vuka-run)) |

## Endpoints and APIs

| name | what it is |
|---|---|
| `@vuka.get(path, *, auth=None, cache=None, name=None, limit=None)` | a GET endpoint; `@vuka.post`, `@vuka.put`, `@vuka.patch` and `@vuka.delete` take the same, without `cache` ([Endpoints](/guide/apis#endpoints)) |
| `@vuka.route(method, path, *, auth=None, cache=None, name=None, limit=None)` | an endpoint for any method ([Endpoints](/guide/apis#endpoints)) |
| `vuka.Request` | an endpoint's request: `method`, `url`, `params`, `query`, `headers`, `body`, `kind`, `visitor` ([Where arguments come from](/guide/apis#where-arguments-come-from)) |
| `vuka.Response(status, body=None, headers=None)` | a response with its status and headers ([What a function returns](/guide/apis#what-a-function-returns)) |
| `vuka.stream(source, *, content_type=…, headers=…, status=200)`, `vuka.sse(source, *, heartbeat=…)`, `vuka.Event` | an endpoint's body sent as it is produced ([Streamed responses](/guide/apis#streamed-responses)) |
| `@vuka.raw(prefix, *, limit=None)`, `vuka.RawRequest`, `vuka.RawResponse`, `vuka.BodyError` | every request under a path prefix, answered whole ([Raw prefixes](/guide/apis#raw-prefixes)) |
| `vuka.api(prefix, *, cors=None, token_only=True, limit=None)` | declares an API prefix: bearer tokens, no cookies ([vuka.api](/guide/apis#vuka-api)) |
| `vuka.Limit(rate, *, per=None, burst=0, key="user", events=False)` | a rate limit for a page, endpoint, API/raw prefix (`limit=`) or `[server.ratelimit]`; 429 + Retry-After ([Rate Limits](/guide/limits)) |
| `vuka.CORS(origins, *, methods=…, headers=…, expose_headers=…, credentials=False, max_age=…)` | which other origins may call the API ([vuka.CORS](/guide/apis#vuka-cors)) |
| `vuka.tokens.issue(user_id, *, name="", ttl=None)` | a bearer token for a user, shown once; returns a `vuka.tokens.Token` ([Tokens](/guide/apis#tokens)) |
| `vuka.tokens.revoke(token)`, `vuka.tokens.revoke_user(user_id)` | ends one token, or every token and session of a user ([Tokens](/guide/apis#tokens)) |
| `vuka.tokens.Token` | `token`, `expires`, `expires_in` ([Tokens](/guide/apis#tokens)) |

## GraphQL: `vuka.graphql`

Needs the `graphql` extra (`pip install 'vuka[graphql]'`); the core has
no dependency on it.

| name | what it is |
|---|---|
| `@vuka.graphql.query(name=None, description=None)` | a module function as a field of the app schema's Query type ([The schema](/guide/graphql#the-schema)) |
| `@vuka.graphql.mutation(name=None, description=None)` | the same, on the Mutation type ([The schema](/guide/graphql#the-schema)) |
| `vuka.graphql.mount(path="/graphql", *, schema=None, auth=None, limit=None, graphiql=None)` | serves the schema: POST executes, GET is GraphiQL in development ([Mounting](/guide/graphql#mounting-auth-rate-limits-tokens-and-cors)) |
| `vuka.graphql.type`, `input`, `interface`, `enum`, `field`, `ID` | Strawberry's schema decorators, re-exported ([The schema](/guide/graphql#the-schema)) |
| `vuka.graphql.GraphQLContext` | a resolver's `info.context`: `ctx`, `user`, `request` ([Arguments](/guide/graphql#where-a-resolver-s-arguments-come-from)) |

## Visitors, users and guards

| name | what it is |
|---|---|
| `vuka.Visitor` | the visitor's session, a mapping of JSON values the engine keeps; `id`, `user`, `user_id`, `perms`, `roles`, `can()`, `cycle()` ([Sessions](/guide/users#sessions)) |
| `@vuka.users(func=None, *, cache=None, login=None, roles=None, throttle=None, live_recheck=None, failed_login_time=None, token_ttl=None, jwt=False)` | the app's user loader: an id in, the user out ([The loader](/guide/users#the-loader)) |
| `vuka.sign_in(user_id, *, login=None)`, `vuka.sign_out()` | sign the visitor in or out when the call returns ([Signing in and out](/guide/users#signing-in-and-out)) |
| `vuka.require_user`, `vuka.requires(*perms)`, `vuka.requires_any(*perms)` | gates the engine checks before a page or endpoint runs ([Gates](/guide/users#gates)) |
| `vuka.Gate` | what the gate functions return ([Gates](/guide/users#gates)) |
| `vuka.login_failed(login, user_id=None)` | counts a failed sign-in in the engine's throttle ([The login throttle](/guide/users#the-login-throttle)) |
| `vuka.login_wait(login, user_id=None)` | `None`, or a `vuka.Throttled(retry_after, message)` when the login is locked ([The login throttle](/guide/users#the-login-throttle)) |
| `vuka.Throttled` | `retry_after` and `message` of a locked login ([The login throttle](/guide/users#the-login-throttle)) |
| `vuka.refresh_user(user_id)` | reloads a user whose record or perms changed ([Keeping users current](/guide/users#keeping-users-current)) |
| `@vuka.guard(func=None, *, name=None)` | a check before a page mounts ([Guards](/guide/users#guards)) |
| `vuka.Redirect(url)` | a guard's answer: send the visitor elsewhere ([Guards](/guide/users#guards)) |
| `vuka.Refuse(code="forbidden", message="")` | a guard's answer: refuse with the engine's error page ([Guards](/guide/users#guards)) |

## Crons, jobs, caches and errors

| name | what it is |
|---|---|
| `@vuka.cron(spec, *, name=None)` | runs a module function on a schedule, by the engine ([Crons](/guide/crons)) |
| `@vuka.job(name=None, queue="default", retries=0, timeout=None, unique=None, schedule=None)` | makes a module function a background job the engine queues; it gains `.enqueue(*args, delay=None, at=None)` and `.aenqueue(…)` ([Background Jobs](/guide/jobs)) |
| `vuka.jobs.get(id)`, `vuka.jobs.cancel(id)`, `vuka.jobs.list(queue=None, limit=0)` | read, cancel and list the engine's queued jobs ([Reading the queue](/guide/jobs#reading-the-queue)) |
| `vuka.jobs.progress(done, total=0, message=None)`, `vuka.jobs.aprogress(…)` | report a run's progress; raises `vuka.jobs.Cancelled` once the run should stop ([Failing, retrying, cancelling](/guide/jobs#failing-retrying-cancelling)) |
| `vuka.jobs.Permanent`, `vuka.jobs.Cancelled`, `vuka.jobs.Job` | a failure no retry mends; the stop signal; the run itself, injectable by annotation ([Background Jobs](/guide/jobs)) |
| `vuka.Cache(ttl=60, tags=(), personal=None)` | lets the engine keep a page's mount or a GET endpoint's response ([The page cache](/guide/performance#the-page-cache)) |
| `vuka.cache.purge(*tags)` | drops cached pages, responses and values by tag, or all of them ([The page cache](/guide/performance#the-page-cache)) |
| `vuka.cache.get`, `set`, `delete`, `remember`, `memo` | the engine's shared cache for your own values ([The shared cache](/guide/performance#the-shared-cache)) |
| `vuka.cache.aget`, `aset`, `adelete`, `aremember` | the same, awaited, for `async def` code ([The shared cache](/guide/performance#the-shared-cache)) |
| `vuka.VukaError` | the package's errors: startup problems, misuse of its API ([Startup checks](/guide/errors#startup-checks)) |
| `vuka.UserError` | a `VukaError` for a mistake in app code caught while serving, printed as one located line ([vuka.UserError](/guide/errors#mistakes-caught-while-serving-vuka-usererror)) |
| `@vuka.on_error`, `vuka.ErrorContext` | hands the exceptions raised while serving to a function of yours, for an error tracker ([Error reports](/guide/errors#error-reports-vuka-on-error)) |

## Databases: `vuka.db`

| name | what it is |
|---|---|
| `vuka.Db` (`vuka.db.Db`) | a connection inside the call's transaction: `execute`, `executemany`, `fetchall`, `fetchone`, `scalar`, `placeholder`, `raw` ([Connections and queries](/guide/databases#connections-and-queries)) |
| `vuka.AsyncDb` (`vuka.db.AsyncDb`) | the same for `async def` handlers, every method awaited ([Async handlers](/guide/databases#async-handlers)) |
| `vuka.db.use(url)` | the database's URL when no setting gives one ([Naming the database](/guide/databases#naming-the-database)) |
| `vuka.db.Database`, `vuka.db.AsyncDatabase` | the pools, singletons; `transaction()` outside a call ([The providers](/guide/databases#the-providers)) |
| `vuka.db.WorkerConnection` | SQLite: a worker thread's own connection ([The providers](/guide/databases#the-providers)) |
| `vuka.db.DbConfig` | the resolved `[db]` table ([The providers](/guide/databases#the-providers)) |
| `vuka.db.parse(url)`, `vuka.db.DbUrl` | a database URL taken apart ([Naming the database](/guide/databases#naming-the-database)) |
| `vuka.db.settings()`, `vuka.db.Settings` | the `[db]` settings as resolved without the engine ([Naming the database](/guide/databases#naming-the-database)) |
| `vuka.query(sql, *, one=False, params=None, name=None)` | a query the engine runs to fill a page's field ([Engine-run reads](/guide/databases#engine-run-reads)) |
| `vuka.exec(sql, *, params=None, reread=())` | a write the engine runs in an event's place ([Engine-run writes](/guide/databases#engine-run-writes)) |
| `vuka.From.url(field)`, `vuka.From.visitor(path)`, `vuka.From.config(key)`, `vuka.From.arg(i)`, `vuka.From.form(field)` | where a query's or a write's parameter comes from ([Engine-run reads](/guide/databases#engine-run-reads), [writes](/guide/databases#engine-run-writes)) |
| `vuka.db.tortoise` | the default ORM: importing it starts Tortoise ORM over `[db]`; the model modules found on their own (`models`, else `app.models`) or named by `[db] models` / `models(*modules)`; `Orm`, the call-scoped `Atomic` transaction, `url()` and `config(aerich=…)` ([Tortoise ORM](/guide/databases#tortoise-orm)) |
| `vuka.db.sqlalchemy` | importing it provides SQLAlchemy's `Engine`, `Session`, `AsyncEngine` and `AsyncSession` ([SQLAlchemy](/guide/databases#sqlalchemy)) |
| `vuka.db.alembic.configure(config, *, project=None, asynchronous=False)` | hands Alembic's `env.py` the app's database URL; `url()` returns it ([Migrations](/guide/databases#migrations-with-alembic)) |

## Testing: `vuka.testing`

| name | what it is |
|---|---|
| `vuka.testing.start(app=".", *, name=None, dev=False, env=None)` | loads the app and serves it on a free port; returns a `TestApp` ([Starting the app](/guide/testing#starting-the-app)) |
| `vuka.testing.TestApp` | `get`, `join`, `publish`, `run_cron`, `as_user`, `sign_out`, `url`, `cookies`, `close` ([Starting the app](/guide/testing#starting-the-app)) |
| `vuka.testing.Page` | an HTTP render: `status`, `headers`, `html`, `find`, `find_all`, `text` ([Reading the HTML](/guide/testing#reading-the-html)) |
| `vuka.testing.LivePage` | a joined page: `click`, `submit`, `event`, `patch`, `upload`, `expect`, `expect_not` ([Driving a live page](/guide/testing#driving-a-live-page)) |
| `vuka.testing.Element` | a found element: `tag`, `attrs`, `attr()`, `classes`, `html`, `inner_html`, `text` ([Reading the HTML](/guide/testing#reading-the-html)) |
| `vuka.testing.EventError` | an event's reply carried an error ([Driving a live page](/guide/testing#driving-a-live-page)) |
| `vuka.testing.CronError` | a cron run by `run_cron` raised ([Crons and sign-in in tests](/guide/testing#crons-and-sign-in-in-tests)) |
| `vuka.testing.requires_engine`, `vuka.testing.available()` | skip tests when the binaries aren't installed ([Skipping](/guide/testing#skipping-without-the-binaries)) |
| `vuka.testing.db_rollback(database=None)`, `vuka.testing.Rollback` | runs a test's calls in one transaction that rolls back ([Tests against the database](/guide/testing#tests-against-the-database)) |
| `vuka.testing.db_truncate(*tables, database=None)` | empties the tables between tests ([Tests against the database](/guide/testing#tests-against-the-database)) |

## In the markup

Names every page, layout and component can read without a field:

| name | what it is |
|---|---|
| `ctx` | the signed-in visitor: `ctx.user`, `ctx.can("perm")` ([The visitor in markup](/guide/users#the-visitor-in-markup)) |
| `messages` | the visitor's flash messages, `{level, text}` each ([Flash messages](/guide/errors#flash-messages)) |
| `request`, `csrfToken`, `page` | the request's path, query and params; the CSRF token; the page's title, component and route ([Built-in variables](/guide/layouts#built-in-variables)) |
| `route(name, …)`, `routePath(name, …)` | a named route's URL, checked at startup ([Linking by name](/guide/pages#linking-by-name)) |
| `{children}` | where a layout's page or a component's content renders ([Layouts](/guide/layouts#layouts), [Template components](/guide/components#template-components)) |
| `ui.*` | the ui kit's components and JS commands ([The ui kit](/guide/components#the-ui-kit), [JS command chains](/guide/pages#js-command-chains)) |

## Environment variables

| variable | what it sets |
|---|---|
| `VUKA_DEV` | development, as `--dev` ([The dev loop](/guide/getting-started#the-dev-loop)) |
| `VUKA_ADDR`, `VUKA_WORKERS`, `VUKA_PROCESSES` | the address, worker threads and processes, over `[server]` ([Running](/guide/configuration#running-vuka-run)) |
| `VUKA_ENGINE_BIN`, `VUKA_BIN` | the engine and compiler to run ([Install](/guide/getting-started#install)) |
| `VUKA_BUILD` | `auto`, `required` or `off`: how the build artifact is used ([The artifact](/guide/deploying#the-artifact-and-vuka-build)) |
| `VUKA_CONFIG` | a settings file over `vuka.toml`, as `--config` ([Where a value comes from](/guide/configuration#where-a-value-comes-from)) |
| `<SECTION>_<KEY>` | any setting: `PAY_RETRIES`, `SERVER_ADDR`, `DB_URL`, `JWT_KEY` ([Where a value comes from](/guide/configuration#where-a-value-comes-from)) |
| `NO_COLOR` | plain console output ([The console](/guide/errors#the-console)) |

## Installed commands

| command | what it is |
|---|---|
| `vuka`, `vuka-engine` | the bundled compiler/project tool and engine, on `PATH` with the package; each passes argv through to the binary untouched ([The vuka Command](/guide/cli#getting-the-command)) |

## Reserved names

`vuka.Prop[T]` (properties of embedded components) and `vuka.spawn(coro)`
(a coroutine that outlives its call) are reserved: naming either is an
error saying it isn't in this version. See
[Limits of This Version](/reference/limits).
