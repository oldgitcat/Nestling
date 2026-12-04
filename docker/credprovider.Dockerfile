# bao-credprovider: the Agent Substrate credential provider backed by OpenBao.
# Build and push like the app and runner images (build context is the repo
# root, the same as docker/app.Dockerfile):
#
#   docker build -f docker/credprovider.Dockerfile -t localhost:5001/bao-credprovider:dev .
#   docker push localhost:5001/bao-credprovider:dev
#
# Pin the digest in deploy/bao/20-credprovider.yaml afterwards.
FROM golang:1.27-alpine AS build
WORKDIR /src
COPY bao-credprovider/go.mod bao-credprovider/go.sum ./
RUN go mod download
COPY bao-credprovider/ ./
RUN CGO_ENABLED=0 go build -trimpath -o /out/bao-credprovider .

FROM scratch
COPY --from=build /out/bao-credprovider /bao-credprovider
USER 65532:65532
ENTRYPOINT ["/bao-credprovider"]
