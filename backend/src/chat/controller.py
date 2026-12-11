from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from src.user.models import UserModel
from src.chat.dtos import (
    ConversationCreateDTO,
    MessageCreateDTO,
    ConversationUpdateDTO,
)
from src.chat.models import (
    Conversation,
    ConversationParticipant,
    Message,
    MessageStatus,
)


MAX_MESSAGE_LENGTH = 5000


# --------------------------------------------------
# COMMON HELPER FUNCTIONS
# --------------------------------------------------

def get_conversation_or_404(
    conversation_id: int,
    db: Session,
):
    conversation = (
        db.query(Conversation)
        .filter(Conversation.id == conversation_id)
        .first()
    )

    if not conversation:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Conversation not found",
        )

    return conversation


def verify_conversation_membership(
    conversation_id: int,
    user_id: int,
    db: Session,
):
    participant = (
        db.query(ConversationParticipant)
        .filter(
            ConversationParticipant.conversation_id == conversation_id,
            ConversationParticipant.user_id == user_id,
        )
        .first()
    )

    if not participant:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You are not a participant in this conversation",
        )

    return participant


# --------------------------------------------------
# CREATE CONVERSATION
# --------------------------------------------------

def create_conversation(
    db: Session,
    current_user_id: int,
    dto: ConversationCreateDTO,
):
    try:
        current_user = db.get(UserModel, current_user_id)

        if not current_user:
            raise HTTPException(
                status_code=404,
                detail="User not found",
            )

        all_participants = set(dto.participant_ids or [])
        all_participants.add(current_user_id)

        existing_user_ids = {
            row[0]
            for row in (
                db.query(UserModel.id)
                .filter(UserModel.id.in_(all_participants))
                .all()
            )
        }

        missing_users = all_participants - existing_user_ids

        if missing_users:
            raise HTTPException(
                status_code=404,
                detail="One or more participants do not exist",
            )

        conversation = Conversation(
            is_group=dto.is_group,
            name=dto.name.strip() if dto.is_group and dto.name else None,
        )

        db.add(conversation)
        db.flush()

        for user_id in all_participants:
            participant = ConversationParticipant(
                user_id=user_id,
                conversation_id=conversation.id,
            )
            db.add(participant)

        db.commit()
        db.refresh(conversation)

        return conversation

    except Exception:
        db.rollback()
        raise


# --------------------------------------------------
# GET USER CONVERSATIONS
# --------------------------------------------------

def get_user_conversations(
    user_id: int,
    db: Session,
):
    participant_records = (
        db.query(ConversationParticipant)
        .filter(ConversationParticipant.user_id == user_id)
        .all()
    )

    return [participant.conversation for participant in participant_records]


# --------------------------------------------------
# GET CONVERSATION MESSAGES
# --------------------------------------------------

def conversation_messages(
    conversation_id: int,
    user_data: UserModel,
    db: Session,
):
    conversation = get_conversation_or_404(conversation_id, db)

    verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=user_data.id,
        db=db,
    )

    return conversation.messages


# --------------------------------------------------
# ADD NEW MEMBER
# --------------------------------------------------

def add_new_member(
    new_user_id: int,
    conversation_id: int,
    user_data: UserModel,
    db: Session,
):
    conversation = get_conversation_or_404(conversation_id, db)

    if not conversation.is_group:
        raise HTTPException(
            status_code=400,
            detail="Cannot add participants to a direct message",
        )

    verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=user_data.id,
        db=db,
    )

    new_user = db.get(UserModel, new_user_id)

    if not new_user:
        raise HTTPException(
            status_code=404,
            detail="User not found",
        )

    existing_participant = (
        db.query(ConversationParticipant)
        .filter(
            ConversationParticipant.conversation_id == conversation_id,
            ConversationParticipant.user_id == new_user_id,
        )
        .first()
    )

    if existing_participant:
        raise HTTPException(
            status_code=400,
            detail="User already exists in this conversation",
        )

    try:
        participant = ConversationParticipant(
            user_id=new_user_id,
            conversation_id=conversation_id,
        )

        db.add(participant)
        db.commit()

        return {"message": "Participant added successfully"}

    except Exception:
        db.rollback()
        raise


# --------------------------------------------------
# ADD NEW MESSAGE
# --------------------------------------------------

def add_new_message(
    conversation_id: int,
    message: MessageCreateDTO,
    user: UserModel,
    db: Session,
):
    get_conversation_or_404(conversation_id, db)

    verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=user.id,
        db=db,
    )

    content = message.content.strip()

    if not content:
        raise HTTPException(
            status_code=400,
            detail="Message cannot be empty",
        )

    if len(content) > MAX_MESSAGE_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"Message cannot exceed {MAX_MESSAGE_LENGTH} characters",
        )

    try:
        new_message = Message(
            conversation_id=conversation_id,
            sender_id=user.id,
            content=content,
        )

        db.add(new_message)
        db.commit()
        db.refresh(new_message)

        return new_message

    except Exception:
        db.rollback()
        raise


# --------------------------------------------------
# GET CONVERSATION DETAILS
# --------------------------------------------------

def get_conversation_details(
    conversation_id: int,
    user_data: UserModel,
    db: Session,
):
    conversation = get_conversation_or_404(conversation_id, db)

    verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=user_data.id,
        db=db,
    )

    participant_user_ids = {
        participant.user_id
        for participant in conversation.participants
    }

    users = (
        db.query(UserModel)
        .filter(UserModel.id.in_(participant_user_ids))
        .all()
    )

    users_by_id = {user.id: user for user in users}

    return {
        "id": conversation.id,
        "name": conversation.name,
        "is_group": conversation.is_group,
        "participants": [
            {
                "id": users_by_id[participant.user_id].id,
                "username": users_by_id[participant.user_id].username,
                "email": users_by_id[participant.user_id].email,
            }
            for participant in conversation.participants
            if participant.user_id in users_by_id
        ],
    }


# --------------------------------------------------
# LEAVE CONVERSATION
# --------------------------------------------------

def leave_room_yourself(
    conversation_id: int,
    user_data: UserModel,
    db: Session,
):
    get_conversation_or_404(conversation_id, db)

    participant = verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=user_data.id,
        db=db,
    )

    try:
        db.delete(participant)
        db.commit()

        return {
            "message": "You left the conversation successfully"
        }

    except Exception:
        db.rollback()
        raise


# --------------------------------------------------
# REMOVE MEMBER BY ADMIN - DEFERRED
# --------------------------------------------------

def delete_by_admin(
    conversation_id: int,
    target_user_id: int,
    user_data: UserModel,
    db: Session,
):
    raise HTTPException(
        status_code=501,
        detail="Admin functionality is not implemented yet",
    )


# --------------------------------------------------
# UPDATE CONVERSATION
# --------------------------------------------------

def update_conversation(
    conversation_id: int,
    dto: ConversationUpdateDTO,
    user_data: UserModel,
    db: Session,
):
    conversation = get_conversation_or_404(conversation_id, db)

    if not conversation.is_group:
        raise HTTPException(
            status_code=400,
            detail="Cannot update details of a direct message",
        )

    verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=user_data.id,
        db=db,
    )

    if dto.name is not None:
        name = dto.name.strip()

        if not name:
            raise HTTPException(
                status_code=400,
                detail="Conversation name cannot be empty",
            )

        conversation.name = name

    try:
        db.commit()
        db.refresh(conversation)

        return conversation

    except Exception:
        db.rollback()
        raise


# --------------------------------------------------
# MARK MESSAGES AS READ
# --------------------------------------------------

def mark_messages_as_read(
    conversation_id: int,
    user_data: UserModel,
    db: Session,
):
    get_conversation_or_404(conversation_id, db)

    verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=user_data.id,
        db=db,
    )

    try:
        unread_statuses = (
            db.query(MessageStatus)
            .join(
                Message,
                Message.id == MessageStatus.message_id,
            )
            .filter(
                Message.conversation_id == conversation_id,
                MessageStatus.user_id == user_data.id,
                MessageStatus.is_read == False,
            )
            .all()
        )

        for record in unread_statuses:
            record.is_read = True

        db.commit()

        return {
            "message": "Messages marked as read successfully"
        }

    except Exception:
        db.rollback()
        raise


# --------------------------------------------------
# SEARCH MESSAGES
# --------------------------------------------------

def search_messages(
    conversation_id: int,
    query: str,
    user_data: UserModel,
    db: Session,
):
    get_conversation_or_404(conversation_id, db)

    verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=user_data.id,
        db=db,
    )

    if not isinstance(query, str) or not query.strip():
        raise HTTPException(
            status_code=400,
            detail="Search query cannot be empty",
        )

    query = query.strip()

    if len(query) > 200:
        raise HTTPException(
            status_code=400,
            detail="Search query is too long",
        )

    return (
        db.query(Message)
        .filter(
            Message.conversation_id == conversation_id,
            Message.content.ilike(f"%{query}%"),
        )
        .order_by(Message.id.desc())
        .all()
    )


# --------------------------------------------------
# GET CONVERSATION PARTICIPANTS
# --------------------------------------------------

def get_conversation_participants_logic(
    conversation_id: int,
    current_user_id: int,
    db: Session,
):
    conversation = get_conversation_or_404(conversation_id, db)

    verify_conversation_membership(
        conversation_id=conversation_id,
        user_id=current_user_id,
        db=db,
    )

    participant_user_ids = {
        participant.user_id
        for participant in conversation.participants
    }

    users = (
        db.query(UserModel)
        .filter(UserModel.id.in_(participant_user_ids))
        .all()
    )

    participants_list = [
        {
            "id": user.id,
            "username": user.username,
            "email": user.email,
        }
        for user in users
    ]

    return {
        "id": conversation.id,
        "name": conversation.name,
        "is_group": conversation.is_group,
        "participants": participants_list,
    }
