FROM rust:1-slim-bookworm AS build
WORKDIR /app
ENV SQLX_OFFLINE=true
COPY . .
RUN --mount=type=cache,target=/usr/local/cargo/registry \
    --mount=type=cache,target=/app/target \
    touch build.rs && cargo build --locked --release && cp target/release/rust_api_scaffold /server

FROM gcr.io/distroless/cc-debian12:nonroot
COPY --from=build /server /server
USER 65532:65532
ENV SERVER_HOST=0.0.0.0
EXPOSE 8080
ENTRYPOINT ["/server"]
