FROM python:3.13-slim AS build

WORKDIR /src
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip wheel --no-cache-dir --wheel-dir /wheels ".[fast,gsheets]"


FROM python:3.13-slim

RUN useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin metrics
COPY --from=build /wheels /wheels
RUN pip install --no-cache-dir --no-index --find-links=/wheels "arquivo-log-metrics[fast,gsheets]" \
    && rm -rf /wheels
COPY config/ /etc/arquivo-log-metrics/

USER metrics
ENTRYPOINT ["arquivo-log-metrics"]
CMD ["--help"]
