"""Decoupled scraping + application pipeline for cv-job-agent.

Runs alongside (never inside) the existing Node app:

    scrapers  ->  message queue  ->  serverless apply worker  ->  Gmail + MongoDB
"""
