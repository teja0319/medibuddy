#!/usr/bin/env python
"""
Medical Report Parser API
Root entry point for the application

Usage:
    python main.py              # Development mode
    python main.py --prod       # Production mode
"""

import sys
import os
import argparse

# Add server to Python path
sys.path.insert(0, os.path.dirname(__file__))

from server.main import app
import uvicorn


def main():
    """Main entry point"""
    parser = argparse.ArgumentParser(
        description="Medical Report Parser API"
    )
    parser.add_argument(
        "--host",
        default="0.0.0.0",
        help="Host to bind to (default: 0.0.0.0)"
    )
    parser.add_argument(
        "--port",
        type=int,
        default=8090,
        help="Port to bind to (default: 8090)"
    )
    parser.add_argument(
        "--reload",
        action="store_true",
        default=True,
        help="Enable auto-reload (default: True)"
    )
    parser.add_argument(
        "--prod",
        action="store_true",
        help="Run in production mode (no reload)"
    )

    args = parser.parse_args()

    # Override reload if production
    if args.prod:
        reload = False
    else:
        reload = args.reload

    print(f"\n{'='*60}")
    print(f"Medical Report Parser API")
    print(f"{'='*60}")
    print(f"Host: {args.host}")
    print(f"Port: {args.port}")
    print(f"Mode: {'Production' if args.prod else 'Development'}")
    print(f"Reload: {reload}")
    print(f"{'='*60}")
    print(f"\nAPI Documentation: http://{args.host}:{args.port}/docs")
    print(f"Health Check: http://{args.host}:{args.port}/health")
    print(f"\n{'='*60}\n")

    uvicorn.run(
        "server.main:app",
        host=args.host,
        port=args.port,
        reload=reload,
        log_level="info",
    )


if __name__ == "__main__":
    main()
