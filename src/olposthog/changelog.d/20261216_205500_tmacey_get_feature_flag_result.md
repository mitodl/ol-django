### Fixed

- `is_enabled` calls PostHog's `get_feature_flag_result` instead of
  `get_feature_flag`, which emits a `DeprecationWarning` since posthog 7.14.0.
