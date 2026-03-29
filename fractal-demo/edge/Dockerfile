FROM cgr.dev/chainguard/go:latest AS builder

WORKDIR /src
COPY edge/go.mod edge/go.sum* /src/
RUN go mod download || true
COPY edge /src
RUN CGO_ENABLED=0 go mod tidy \
	&& CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o /out/edge .

FROM gcr.io/distroless/static-debian12:nonroot
WORKDIR /app
COPY --from=builder /out/edge /app/edge
EXPOSE 8080
CMD ["/app/edge", "--port", "8080", "--store-dir", "/tmp/fractal-shards"]
