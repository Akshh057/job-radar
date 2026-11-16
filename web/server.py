"""
Web Server for HiringSonar.
Lightweight, zero-dependency Python HTTP server delivering the Job Board web application
and REST API endpoints for job browsing, statistics, and recruiter submissions.
"""

import os
import json
import urllib.parse
from http.server import HTTPServer, BaseHTTPRequestHandler
from typing import Dict, Any

from database import (
    get_jobs, get_job_by_id, increment_job_view,
    save_featured_submission, save_vip_alert, get_stats, DEFAULT_DB_PATH
)

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")

class HiringSonarHandler(BaseHTTPRequestHandler):
    def send_json(self, status_code: int, data: Any):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS, HEAD")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query)

        # API: Get jobs list
        if path == "/api/jobs":
            q = query.get("q", [None])[0]
            market = query.get("market", [None])[0]
            city = query.get("city", [None])[0]
            remote_only = query.get("remote", ["0"])[0] in ["1", "true"]
            tag = query.get("tag", [None])[0]
            limit = int(query.get("limit", [50])[0])
            offset = int(query.get("offset", [0])[0])
            
            jobs = get_jobs(
                query=q,
                market=market if market and market != "all" else None,
                city=city if city and city != "all" else None,
                remote_only=remote_only,
                tag=tag,
                limit=limit,
                offset=offset
            )
            return self.send_json(200, {"jobs": jobs, "count": len(jobs)})

        # API: Single job detail
        elif path.startswith("/api/jobs/"):
            job_id = path.replace("/api/jobs/", "").strip()
            job = get_job_by_id(job_id)
            if job:
                increment_job_view(job_id)
                return self.send_json(200, {"job": job})
            return self.send_json(404, {"error": "Job not found"})

        # API: Global statistics
        elif path == "/api/stats":
            stats = get_stats()
            return self.send_json(200, stats)

        # Static assets
        filepath = ""
        content_type = "text/html; charset=utf-8"
        
        if path in ["/", "/index.html"]:
            filepath = os.path.join(STATIC_DIR, "index.html")
            content_type = "text/html; charset=utf-8"
        elif path == "/styles.css":
            filepath = os.path.join(STATIC_DIR, "styles.css")
            content_type = "text/css; charset=utf-8"
        elif path == "/app.js":
            filepath = os.path.join(STATIC_DIR, "app.js")
            content_type = "application/javascript; charset=utf-8"
        else:
            # Fallback for relative requests
            clean_path = path.lstrip("/")
            candidate = os.path.join(STATIC_DIR, clean_path)
            if os.path.exists(candidate) and os.path.isfile(candidate):
                filepath = candidate
                if candidate.endswith(".css"):
                    content_type = "text/css"
                elif candidate.endswith(".js"):
                    content_type = "application/javascript"
                elif candidate.endswith(".png"):
                    content_type = "image/png"
                elif candidate.endswith(".svg"):
                    content_type = "image/svg+xml"

        if filepath and os.path.exists(filepath):
            with open(filepath, "rb") as f:
                content = f.read()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        else:
            self.send_response(404)
            self.end_headers()
            self.wfile.write(b"404 Not Found")

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        
        if path == "/api/alerts/subscribe":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length)
                data = json.loads(body.decode("utf-8"))
                
                email = data.get("email", "").strip()
                if not email or "@" not in email:
                    return self.send_json(400, {"error": "Valid email address is required"})
                    
                ok = save_vip_alert(data)
                if ok:
                    return self.send_json(201, {"success": True, "message": "Alert subscription saved!"})
                return self.send_json(500, {"error": "Failed to save alert subscription"})
            except Exception as e:
                return self.send_json(500, {"error": str(e)})

        elif path == "/api/featured/submit":
            try:
                content_length = int(self.headers.get("Content-Length", 0))
                body = self.rfile.read(content_length)
                data = json.loads(body.decode("utf-8"))
                
                # Validation
                required = ["company", "title", "apply_url", "contact_email", "description"]
                for f in required:
                    if not data.get(f):
                        return self.send_json(400, {"error": f"Missing required field: {f}"})
                        
                sub_id = save_featured_submission(data)
                return self.send_json(201, {
                    "success": True,
                    "submission_id": sub_id,
                    "message": "Submission received! We'll review and invoice via email within 2 hours."
                })
            except Exception as e:
                return self.send_json(500, {"error": str(e)})

        self.send_json(404, {"error": "Not Found"})

    def log_message(self, format, *args):
        # Clean terminal logging
        print(f"[Web] {self.address_string()} - {format % args}")

def run_server(host: str = "0.0.0.0", port: int = 5050):
    server_address = (host, port)
    httpd = HTTPServer(server_address, HiringSonarHandler)
    print(f"\n🚀 HiringSonar Website running at http://localhost:{port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping web server...")
        httpd.server_close()

if __name__ == "__main__":
    run_server()
