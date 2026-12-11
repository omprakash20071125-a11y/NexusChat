from src.utils.db import Base, engine

# Register all models
from src.user.models import UserModel
from src.chat.models import (
    Conversation,
    ConversationParticipant,
    Message,
    MessageStatus,
)

Base.metadata.create_all(bind=engine)

print("All tables created successfully!")