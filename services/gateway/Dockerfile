FROM python:3.11-slim

WORKDIR /app

# system deps (postgres driver needs gcc sometimes)
RUN apt-get update && apt-get install -y \
    gcc \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

# Copy dev requirements for testing (optional)
COPY requirements-dev.txt* ./ 
RUN if [ -f requirements-dev.txt ]; then pip install --no-cache-dir -r requirements-dev.txt; fi

# Copy source code
COPY src ./src

# Copy tests (for integration/E2E testing)
COPY tests ./tests
COPY pytest.ini* ./ 

CMD ["python", "-m", "src.main"]