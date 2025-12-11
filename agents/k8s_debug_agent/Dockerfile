FROM python:3.12-slim

WORKDIR /app

# Copy all files for package installation
COPY . /app/

# Install the package with dependencies
RUN pip install --no-cache-dir .

# Create non-root user and set permissions
RUN useradd -m -u 1000 agent && \
    chmod -R g+rwX /app && \
    chgrp -R 0 /app && \
    chown -R agent:agent /app

# Run as non-root user
USER 1000

CMD ["python", "-c", "from a2a_agent import run; run()"]
