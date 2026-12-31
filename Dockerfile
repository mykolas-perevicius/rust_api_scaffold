FROM rust:1-slim-bookworm AS build
WORKDIR /app
ENV SQLX_OFFLINE=true
COPY . .
ARG CACHE_NAMESPACE=starter-v2
RUN --mount=type=secret,id=build_ca \
    --mount=type=cache,id=${CACHE_NAMESPACE}-registry,target=/usr/local/cargo/registry \
    --mount=type=cache,id=${CACHE_NAMESPACE}-target,target=/app/target,sharing=locked \
    if [ -f /run/secrets/build_ca ]; then export CARGO_HTTP_CAINFO=/run/secrets/build_ca; fi && \
    touch build.rs && cargo build --locked --release && cp target/release/rust_api_scaffold /server

FROM gcr.io/distroless/cc-debian12:nonroot
COPY --from=build /server /server
USER 65532:65532
ENV SERVER_HOST=0.0.0.0
EXPOSE 8080
ENTRYPOINT ["/server"]
