"""Viewer analytics — PLAN ONLY, not implemented yet.

Build this after the first ~10 uploads, when there is data worth reading. Until
then any "best time to post" advice is a guess.

What it will do
---------------
Pull your own channel's numbers through the **YouTube Analytics API**
(``youtubeAnalytics.reports.query``), which needs OAuth sign-in to your channel
(scope ``yt-analytics.readonly``), not an API key:

==========================  =====================================================
Question                    Metrics / dimensions
==========================  =====================================================
Who watches (age, gender)   dimensions=ageGroup,gender · metrics=viewerPercentage
Where they come from        dimensions=insightTrafficSourceType · metrics=views
Which videos hold them      dimensions=video · metrics=averageViewPercentage,
                            averageViewDuration, views, subscribersGained
Where they drop off         dimensions=elapsedVideoTimeRatio (per video) ·
                            metrics=audienceWatchRatio
Shorts vs long-form         filters=creatorContentType==SHORTS / VIDEO_ON_DEMAND
Day-of-week pattern         dimensions=day · metrics=views (group by weekday)
==========================  =====================================================

Known limit: the "when your viewers are on YouTube" heat map in YouTube Studio is
**not** exposed by the Analytics API as far as we know. Posting-time advice will
come from day-level views of your own uploads plus that Studio chart read
manually.

Planned commands::

    autoclip cuan analytics login      # OAuth once, token kept in the keyring
    autoclip cuan analytics report     # markdown report under <home>/analytics/

Dependencies to add then: ``google-auth-oauthlib`` (OAuth desktop flow).
"""

from __future__ import annotations


class AnalyticsNotReady(NotImplementedError):
    pass


def report(*_args, **_kwargs):
    raise AnalyticsNotReady(
        "Analitik penonton baru dibuat setelah ada ±10 video terunggah. "
        "Rencananya ada di autoclip/cuan/analytics.py."
    )
