# Playwright image with Python 3.11+
FROM mcr.microsoft.com/playwright/python:v1.55.0-noble

# Environment variables
ENV PYTHONUNBUFFERED=1
ENV PORT=8080
ENV QA_OUTPUT_DIR=/app/artifacts
ENV NODE_VERSION=20.x

# Install Node.js
RUN apt-get update && apt-get install -y curl \
    && curl -fsSL https://deb.nodesource.com/setup_${NODE_VERSION} | bash - \
    && apt-get install -y nodejs \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Copy the entire project
COPY . .

# Install Python package and dependencies
RUN pip install --no-cache-dir -e ".[full]"

# Build the frontend
WORKDIR /app/frontend
RUN npm install
RUN npm run build

# Return to app directory
WORKDIR /app

# Create artifacts directory
RUN mkdir -p /app/artifacts

# Expose port
EXPOSE 8080

# Start the application
CMD ["qa-agent", "serve", "--host", "0.0.0.0", "--port", "8080"]
