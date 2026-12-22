#!/bin/sh
# Starts the optional SearXNG search engine for OrgScrapper, on http://127.0.0.1:8080 only.
# Needs Docker. Run it with:  sh searxng/start-searxng.sh
# The first start downloads SearXNG (about 200 MB).
set -e
cd "$(dirname "$0")"

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker is not installed: https://www.docker.com/products/docker-desktop/"
  echo "OrgScrapper works without SearXNG: it then uses its built-in web search."
  exit 1
fi
if ! docker info >/dev/null 2>&1; then
  echo "Docker is not running. Start Docker Desktop (or the docker service), then try again."
  exit 1
fi

if docker container inspect searxng >/dev/null 2>&1; then
  docker start searxng >/dev/null
else
  echo "Creating the SearXNG container. The first download can take a few minutes ..."
  SECRET=$(openssl rand -hex 32 2>/dev/null || head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')
  docker run -d --name searxng --restart unless-stopped \
    -p 127.0.0.1:8080:8080 \
    -v "$(pwd):/etc/searxng" \
    -e SEARXNG_BASE_URL=http://127.0.0.1:8080/ \
    -e SEARXNG_SECRET="$SECRET" \
    searxng/searxng:latest >/dev/null
fi

echo "Waiting for SearXNG to answer ..."
i=0
while [ $i -lt 60 ]; do
  if curl -sf "http://127.0.0.1:8080/search?q=test&format=json" >/dev/null 2>&1; then
    echo "SearXNG is running at http://127.0.0.1:8080"
    echo "In OrgScrapper, open the Search menu and choose Auto or SearXNG only."
    echo "To stop it: docker stop searxng"
    exit 0
  fi
  i=$((i + 1))
  sleep 2
done
echo "SearXNG started but does not answer yet. Check it with: docker logs searxng"
exit 1
