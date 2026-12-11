
import jwt

from fastapi import HTTPException

from src.chat import controller
from src.chat.dtos import MessageCreateDTO
from src.chat.models import ConversationParticipant
from src.realtime.socket_server import sio
from src.user.models import UserModel
from src.utils.db import SessionLocal
from src.utils.settings import settings


MAX_MESSAGE_LENGTH = 5000

@sio.event
async def connect(sid, environ, auth):

    if not isinstance(auth, dict):
        print(f"Connection rejected: invalid authentication for {sid}")
        return False

    token = auth.get("token")

    if not isinstance(token, str) or not token or len(token) > 10000:
        print(f"Connection rejected: missing or invalid token for {sid}")
        return False

    db = SessionLocal()

    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
        )

        user_id = payload.get("_id")

        if (
            not isinstance(user_id, int)
            or isinstance(user_id, bool)
            or user_id <= 0
        ):
            print(f"Connection rejected: invalid user ID for {sid}")
            return False

        user = db.get(UserModel, user_id)

        if not user:
            print(f"Connection rejected: user not found for {sid}")
            return False

        await sio.save_session(
            sid,
            {"user_id": user.id},
        )

        print(f"User {user.id} connected successfully")

    except jwt.ExpiredSignatureError:
        print(f"Connection rejected: expired token for {sid}")
        return False

    except jwt.InvalidTokenError:
        print(f"Connection rejected: invalid token for {sid}")
        return False

    except Exception:
        print(f"Connection failed due to a server error for {sid}")
        return False

    finally:
        db.close()


@sio.event
async def disconnect(sid, reason=None):
    """
    Update user's offline status when their last socket disconnects.
    """

    db = SessionLocal()

    try:
        session = await sio.get_session(sid)
        user_id = session.get("user_id")

        if not user_id:
            return

        # Check whether this user has another active connection.
        # A user may be connected from multiple tabs or devices.
        active_sockets = await sio.manager.get_participants("/", None)

        user_has_other_connections = False

        for participant_sid, _ in active_sockets:
            if participant_sid == sid:
                continue

            try:
                other_session = await sio.get_session(participant_sid)

                if other_session.get("user_id") == user_id:
                    user_has_other_connections = True
                    break

            except Exception:
                continue

        if not user_has_other_connections:
            user = db.get(UserModel, user_id)

            if user:
                from datetime import datetime, timezone

                user.is_online = False
                user.last_seen = datetime.now(timezone.utc)

                db.commit()

                print(f"User {user_id} is now offline")

    except Exception:
        db.rollback()
        print(f"Error handling disconnect for socket {sid}")

    finally:
        db.close()


# --------------------------------------------------
# JOIN ROOM
# --------------------------------------------------

@sio.on("join_room")
async def join_room(sid, data):
    """
    Join a conversation room only if the authenticated
    user is a participant in that conversation.

    Expected payload:
    {
        "conversation_id": 5
    }
    """

    if not isinstance(data, dict):
        return {"error": "Invalid request payload"}

    conversation_id = data.get("conversation_id")

    if (
        not isinstance(conversation_id, int)
        or isinstance(conversation_id, bool)
        or conversation_id <= 0
    ):
        return {"error": "Invalid conversation_id"}

    try:
        session = await sio.get_session(sid)
        user_id = session.get("user_id")

        if not user_id:
            return {"error": "Unauthorized"}

        db = SessionLocal()

        try:
            # Verify that the user belongs to this conversation.
            participant = (
                db.query(ConversationParticipant)
                .filter(
                    ConversationParticipant.user_id == user_id,
                    ConversationParticipant.conversation_id
                    == conversation_id,
                )
                .first()
            )

            if not participant:
                return {
                    "error": "You are not a member of this conversation"
                }

            room_name = str(conversation_id)

            await sio.enter_room(sid, room_name)

            print(f"User {user_id} joined conversation {conversation_id}")

            return {
                "status": "success",
                "room": room_name,
            }

        finally:
            db.close()

    except Exception:
        print(f"Error joining room for socket {sid}")
        return {"error": "Internal server error"}


# --------------------------------------------------
# SEND MESSAGE
# --------------------------------------------------

@sio.on("send_message")
async def handle_send_message(sid, data):
    """
    Save a message in PostgreSQL and broadcast it
    to the conversation room.

    Expected payload:
    {
        "conversation_id": 5,
        "content": "Hello world!"
    }
    """

    if not isinstance(data, dict):
        return {"error": "Invalid request payload"}

    conversation_id = data.get("conversation_id")
    content = data.get("content")

    if (
        not isinstance(conversation_id, int)
        or isinstance(conversation_id, bool)
        or conversation_id <= 0
    ):
        return {"error": "Invalid conversation_id"}

    if not isinstance(content, str):
        return {"error": "Message content must be a string"}

    content = content.strip()

    if not content:
        return {"error": "Message cannot be empty"}

    if len(content) > MAX_MESSAGE_LENGTH:
        return {
            "error": f"Message cannot exceed {MAX_MESSAGE_LENGTH} characters"
        }

    try:
        session = await sio.get_session(sid)
        user_id = session.get("user_id")

        if not user_id:
            return {"error": "Unauthorized"}

        db = SessionLocal()

        try:
            user = db.get(UserModel, user_id)

            if not user:
                return {"error": "User not found"}

            # Reuse your existing chat controller.
            # It must enforce conversation membership too.
            dto = MessageCreateDTO(content=content)

            saved_message = controller.add_new_message(
                conversation_id=conversation_id,
                message=dto,
                user=user,
                db=db,
            )

            message_payload = {
                "id": saved_message.id,
                "conversation_id": saved_message.conversation_id,
                "sender_id": saved_message.sender_id,
                "content": saved_message.content,
                "created_at": saved_message.created_at.isoformat(),
            }

        finally:
            db.close()

        # Broadcast only after the database operation succeeds.
        await sio.emit(
            "new_message",
            message_payload,
            room=str(conversation_id),
        )

        return {
            "status": "sent",
            "message": message_payload,
        }

    except HTTPException as e:
        return {
            "error": e.detail,
            "status_code": e.status_code,
        }

    except Exception:
        print(f"Unexpected error while sending message from socket {sid}")
        return {"error": "Internal server error"}
