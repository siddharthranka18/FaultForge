from fastapi import FastAPI

app = FastAPI(title="FaultForge Orders Service")


@app.get("/health")
def health_check():
    return {
        "status": "ok",
        "service": "orders-service"
    }