"""Signals sent by the API gateway authentication backend."""

from django.dispatch import Signal

# Sent once ApisixRemoteUserBackend (or a subclass) has authenticated a user,
# after the transaction the user was looked up, created or updated in has
# committed. The sender is always ApisixRemoteUserBackend.
# The middleware authenticates on every request that carries the userinfo
# header, so this is sent on every request whose header resolves to a user
# allowed to authenticate, not only at login.
#
# Keyword arguments:
#   request: the HTTP request, a Channels scope dict, or None if authenticate()
#     was called without a request
#   user: the authenticated user
#   decoded_headers: the decoded userinfo header, or {} if it didn't decode
#   created: True if the user was created by this request
user_synced = Signal()
