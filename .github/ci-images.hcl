# The api and web images that CI's install and upgrade jobs test (.github/workflows/ci.yml), built in parallel
# with `docker buildx bake`. They read the release workflow's build cache (scopes api and web) and never write it.

group "default" {
  targets = ["api", "web"]
}

target "api" {
  context    = "."
  dockerfile = "api/Dockerfile"
  tags       = ["ghcr.io/devleaps/tempa-community-api:ci"]
  cache-from = ["type=gha,scope=api"]
}

target "web" {
  context    = "."
  dockerfile = "web/Dockerfile"
  tags       = ["ghcr.io/devleaps/tempa-community-web:ci"]
  cache-from = ["type=gha,scope=web"]
}
