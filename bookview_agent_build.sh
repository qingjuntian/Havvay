docker buildx build --platform linux/amd64 --load  -t agent-starter:2026-12-19 ./agent-starter
docker save -o agent-starter-linux-amd64.tar agent-starter:2026-12-19

docker buildx build --platform linux/amd64 --load  -t bookview:2026-12-19 ./bookview
docker save -o bookview-linux-amd64.tar bookview:2026-12-19

