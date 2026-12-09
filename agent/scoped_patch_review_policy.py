"""Version the admission of a changed view separately from its author's patch reply."""

VERSION = "scoped-patch-independent-review-v1"
KEY = "scoped_patch_review_policy"
REASON = "scoped_patch_awaiting_independent_review"


def pinned(policy, versions):
    version = policy.get(KEY)
    if version not in (None, VERSION) or (VERSION in versions) != bool(version):
        raise ValueError("Scoped patch review policy differs from the pinned run version")
    return version
