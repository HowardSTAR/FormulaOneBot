"""Explicit switches for optional behavioural analytics and external forwarding."""
import os


def analytics_enabled() -> bool:
    return os.getenv('ANALYTICS_ENABLED', '').strip().lower() in {'1', 'true', 'yes'}


def analytics_allowed(request) -> bool:
    return analytics_enabled() and request.cookies.get("f1hub_stats") == "v1-yes"


def posthog_enabled() -> bool:
    return analytics_enabled() and os.getenv('POSTHOG_ENABLED', '').strip().lower() in {'1', 'true', 'yes'}
