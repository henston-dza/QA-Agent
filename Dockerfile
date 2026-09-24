# Use Playwright's official Python image which includes all browser dependencies
FROM mcr.microsoft.com/playwright/python:v1.55.0-noble

# Set environment variables
ENV PYTHONUNBUFFERED=1
ENV PORT=8080
ENV QA_OUTPUT_DIR=/app/artifacts
ENV NODE_VERSION=20.x

# Install Node.js for building the frontend
RUN apt-get update && apt-get install -y curl \
    && curl -fsSL https://deb.nodesource.com/setup_${NODE_VERSION} | bash - \
    && apt-get install -y nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy python dependencies
COPY pyproject.toml requirements.txt ./
COPY qa_agent ./qa_agent

# Install python dependencies
RUN pip install --no-cache-dir -e '.[full]'
RUN python -m playwright install chromium

# Copy frontend source and build it
COPY frontend/package.json frontend/package-lock.json* frontend/pnpm-lock.yaml* frontend/
WORKDIR /app/frontend
RUN npm install
COPY frontend/ ./
RUN npm run build

# Go back to app directory and copy the rest of the source
WORKDIR /app
COPY . .

# Ensure artifacts directory exists
RUN mkdir -p /app/artifacts

# Expose the port
EXPOSE 8080

# Run the QA agent server
CMD ["qa-agent", "serve", "--host", "0.0.0.0", "--port", "8080"]
