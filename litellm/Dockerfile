# syntax=docker/dockerfile:1

# Thin, non-root production-aligned wrapper around the official LiteLLM OSS image.
# Starting in v1.111+, ghcr.io/berriai/litellm is the unified non-root Wolfi image
# (USER 65532:65532, ENV LITELLM_NON_ROOT=true), superseding the legacy
# ghcr.io/berriai/litellm-non_root repository (last tagged at v1.110.4).
#
# Production CI supply-chain gate — verify the Sigstore keyless cosign signature
# (and pin by @sha256 digest) before promoting to production:
#   cosign verify \
#     --certificate-identity https://github.com/BerriAI/project-releaser/.github/workflows/release.yml@refs/heads/main \
#     --certificate-oidc-issuer https://token.actions.githubusercontent.com \
#     ghcr.io/berriai/litellm:v1.112.1
#
# Base image ENTRYPOINT is ["/app/docker-entrypoint.sh"], which defaults to the
# `proxy` component and forwards CMD flags (leading "-") directly to `litellm`.
ARG LITELLM_VERSION=v1.112.1
FROM ghcr.io/berriai/litellm:${LITELLM_VERSION}

# Bake declarative proxy config and Entra ID Content Safety guardrail subclass
# while keeping the base image's non-root runtime user (UID 65532).
# Avoid BuildKit-only COPY --chmod flags so ACR Tasks remote builds work cleanly.
COPY config.yaml /app/config.yaml
COPY azure_entra_content_safety.py /app/azure_entra_content_safety.py

EXPOSE 4000

CMD ["--config", "/app/config.yaml", "--port", "4000", "--host", "0.0.0.0"]
