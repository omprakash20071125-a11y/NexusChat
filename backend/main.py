
import socketio
from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.utils.db import Base, engine
from src.user.router import user_routes
from src.chat.router import chat_routes
from src.realtime.socket_server import sio

# Register Socket.IO event handlers
import src.realtime.events

load_dotenv()

# Create database tables
Base.metadata.create_all(bind=engine)

# FastAPI application
api = FastAPI(title="NexusChat - Real Time Chat Application")

api.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "https://nexuschat-frontend.vercel.app",
        "http://localhost:5500",
        "http://127.0.0.1:5500",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register API routers
api.include_router(user_routes)
api.include_router(chat_routes)


@api.get("/")
def health():
    return {"message": "NexusChat server is running fine!"}


# Combine FastAPI and Socket.IO
socket_app = socketio.ASGIApp(
    sio,
    other_asgi_app=api,
)
