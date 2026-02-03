# Scalable Event-Driven Notification System

A production-style backend system for reliable notification delivery using async processing, retries, and observability.

## Tech Stack
- FastAPI
- PostgreSQL
- Redis
- Celery
- SMTP (Gmail)

## Architecture Overview
Client → FastAPI → PostgreSQL → Redis → Celery Workers → Providers

## Features
- Asynchronous notification delivery
- Idempotent ingestion API
- Retry with exponential backoff
- Per-user, per-channel rate limiting
- Delivery deduplication
- Real SMTP email integration
- Delivery observability and stats endpoints

## Running Locally

1. Create virtual environment
2. Install dependencies
3. Set environment variables
4. Start Redis and Postgres
5. Run API and Celery worker

## API
- POST `/notify`
- GET `/stats`
- GET `/stats/failures`
