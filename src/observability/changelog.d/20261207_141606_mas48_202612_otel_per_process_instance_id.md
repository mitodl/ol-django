### Fixed

- Each worker of a multi-process server now exports its own metric series.
  Before, every worker in a pod inherited the pod's `service.instance.id` from
  `OTEL_RESOURCE_ATTRIBUTES`, their cumulative counters landed on one series,
  and `rate()` read each switch between them as a counter reset. mit-learn
  (two granian workers per pod) reported about 30,000 req/s while its gateway
  saw about 30 req/s for the whole site. Where the app loads in each worker
  (granian, gunicorn without `--preload`, uwsgi with lazy apps) the id is now
  `<base id>-<pid>`. Where it loads before forking, the SDK replaces the id
  with a random one in each child. Expect one series set per worker, and a new
  one each time a worker is respawned.

### Changed

- Raised the minimum `opentelemetry-sdk` to 1.44.0, the first release that
  gives a forked child its own `service.instance.id`. Without it, servers that
  load the app before forking still put every worker on one series.
