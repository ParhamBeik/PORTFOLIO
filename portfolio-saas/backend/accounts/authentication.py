"""JWT sign-in: the demo user's limits, and telling Sentry WHICH member hit an error."""
from django.conf import settings
from rest_framework_simplejwt.authentication import JWTAuthentication

from . import demo


class SentryUserJWTAuthentication(JWTAuthentication):
    """`send_default_pii=False` stays on, so no email, IP or cookie is sent.

    Set here rather than in middleware because DRF authenticates inside the
    view: a middleware only ever sees an anonymous user on a JWT request.
    """

    def authenticate(self, request):
        result = super().authenticate(request)
        # Here because every signed-in request passes through it, whatever its view.
        if result is not None and demo.is_demo(result[0]):
            demo.check_request(request)
        if result is not None and settings.SENTRY_DSN:
            import sentry_sdk

            sentry_sdk.set_user({"id": str(result[0].pk)})
        return result
