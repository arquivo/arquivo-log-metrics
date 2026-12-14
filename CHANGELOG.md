# CHANGELOG

<!-- version list -->

## v1.3.0 (2026-12-14)

### Features

- **cli**: Leave files out with --exclude, and stop early on read-only partials
  ([`c2d9f9e`](https://github.com/arquivo/arquivo-log-metrics/commit/c2d9f9ef25a4fbf7b1e50af155a092c5cf7909ef))


## v1.2.0 (2026-12-14)

### Features

- File patterns, dry runs, and page counts for memorial and sobre
  ([#2](https://github.com/arquivo/arquivo-log-metrics/pull/2),
  [`7cd3bd9`](https://github.com/arquivo/arquivo-log-metrics/commit/7cd3bd9d409b6cec8c120350e47ad0432edec564))

- **config**: Pages.extensions allowlist; memorial and sobre count only extension-less and HTML
  paths as pages ([#2](https://github.com/arquivo/arquivo-log-metrics/pull/2),
  [`7cd3bd9`](https://github.com/arquivo/arquivo-log-metrics/commit/7cd3bd9d409b6cec8c120350e47ad0432edec564))


## v1.1.0 (2026-12-14)

### Features

- Daily rows with a column per metric, and a faster map
  ([#1](https://github.com/arquivo/arquivo-log-metrics/pull/1),
  [`c54a329`](https://github.com/arquivo/arquivo-log-metrics/commit/c54a3292ebd1901276948068ef2fb1ba10429210))

### Performance Improvements

- **map**: Read tar members directly, pass blocks to the workers through shared memory, and match
  client addresses as integers ([#1](https://github.com/arquivo/arquivo-log-metrics/pull/1),
  [`c54a329`](https://github.com/arquivo/arquivo-log-metrics/commit/c54a3292ebd1901276948068ef2fb1ba10429210))


## v1.0.0 (2026-12-14)

- Initial Release
