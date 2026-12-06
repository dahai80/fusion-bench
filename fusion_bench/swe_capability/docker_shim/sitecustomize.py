"""Auto-imported shim (via PYTHONPATH) for the upstream multi-swe-bench harness.

The harness calls docker_client.api.build() without a platform argument. With
the containerd image store, a FROM image whose stored platform (linux/amd64)
differs from the host platform (linux/arm64) makes BuildKit re-resolve the
manifest from the registry — and the swebench base images are amd64-only, so
the build dies with "no match for platform in manifest". This shim pins the
build platform to linux/amd64 (OrbStack runs amd64 images via Rosetta) without
modifying the third-party harness itself."""

import logging

logger = logging.getLogger(__name__)

BUILD_PLATFORM = "linux/amd64"

try:
    import docker.api.build

    _orig_build = docker.api.build.BuildApiMixin.build

    def _build_with_platform(self, *args, **kwargs):
        kwargs.setdefault("platform", BUILD_PLATFORM)
        logger.info("docker_shim: build platform pinned to %s", BUILD_PLATFORM)
        return _orig_build(self, *args, **kwargs)

    docker.api.build.BuildApiMixin.build = _build_with_platform
    logger.info("docker_shim: docker api.build platform shim installed")
except Exception as exc:  # noqa: BLE001 — shim must never break harness startup
    logger.warning("docker_shim: failed to install platform shim: %s", exc)
