"""URL routes for the apigateway app's login and logout views."""

from django.urls import path
from mitol.apigateway.views import ApiGatewayLoginView, ApiGatewayLogoutView

urlpatterns = [
    path("applogin/", ApiGatewayLoginView.as_view(), name="apigateway-login"),
    path("applogout/", ApiGatewayLogoutView.as_view(), name="apigateway-logout"),
]
