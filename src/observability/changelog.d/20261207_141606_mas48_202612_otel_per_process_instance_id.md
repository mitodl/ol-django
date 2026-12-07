### Fixed

- `service.instance.id` now ends in the process id, so each worker of a
  multi-process server (granian, gunicorn, uwsgi with lazy apps) exports its
  own metric series. Before, every worker in a pod inherited the pod's id from
  `OTEL_RESOURCE_ATTRIBUTES`, their cumulative counters landed on one series,
  and `rate()` read each switch between them as a counter reset. mit-learn
  (two granian workers per pod) reported about 30,000 req/s while its gateway
  saw about 30 req/s for the whole site. Expect about one series set per worker, and a new
  one each time a worker is respawned.
