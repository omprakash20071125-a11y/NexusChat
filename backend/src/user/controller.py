from fastapi import HTTPException, status, Request, BackgroundTasks,Depends
from src.user.dtos import UserCreate,LoginSchema
from sqlalchemy.orm import Session
from src.user.models import UserModel
from pwdlib import PasswordHash
from sqlalchemy import or_
import jwt
from src.utils.settings import settings
from datetime import datetime , timedelta, timezone
from jwt.exceptions import InvalidTokenError
from src.utils.mail import send_email
import secrets
import hashlib
import base64
from urllib.parse import urlencode
from google.oauth2 import id_token
import httpx
from google.auth.transport.requests import Request as GoogleRequest
from fastapi.responses import RedirectResponse, JSONResponse

password_hash = PasswordHash.recommended()


# helper functions 
def get_password_hash(password):
    return password_hash.hash(password)

def verify_password(plain_password,hashed_password):
    return password_hash.verify(plain_password, hashed_password)


# registering user
async def register(body:UserCreate, db:Session,bg_task: BackgroundTasks):

    is_user = db.query(UserModel).filter(UserModel.username == body.username).first()
    if is_user:
        raise HTTPException(400, detail="Username already exist ..")

    is_user = db.query(UserModel).filter(UserModel.email == body.email).first()

    if is_user:
        raise HTTPException(400,detail = "email already exist ..")
    
    data = body.model_dump()

    hash_password = get_password_hash(body.password)

    user = UserModel(
        username = data["username"],
        hash_password = hash_password,
        email = data["email"]
        )
    db.add(user)
    db.commit()
    db.refresh(user)

    # bg_task.add_task(send_email, [user.email])
    
    return user

# login user
def login_user(body:LoginSchema,db:Session):
    data = db.query(UserModel).filter(UserModel.email == body.email).first()
    if not data:
        raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED ,detail="wrong email")

    if not verify_password(body.password,data.hash_password):
        raise HTTPException(status_code = status.HTTP_401_UNAUTHORIZED ,detail="wrong password")

    exp_time = datetime.now() + timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    token = jwt.encode({"_id":data.id,"exp":exp_time.timestamp()}, settings.SECRET_KEY, settings.ALGORITHM )

    return {"token": token}

# headers 
def is_authenticated(request: Request, db:Session):    
    try:
        token = request.headers.get("authorization")
        if not token:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,detail="you are unauthorized")
        token = token.split(" ")[-1]
        data = jwt.decode(token,settings.SECRET_KEY,settings.ALGORITHM) # user data(payload)
        user_id = data.get("_id")
        
        user = db.query(UserModel).filter(UserModel.id == user_id).first()
        if not user:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,detail="you are unauthorized")
        
        return user
    except InvalidTokenError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED,detail="you are unauthorized")

def search(query: str,main_user : UserModel,db:Session):
    users = (
      db.query(UserModel)
      .filter(
          or_(
              UserModel.username.ilike(f"%{query}%"),
              UserModel.email.ilike(f"%{query}%"),
          ),
          UserModel.id != main_user.id,
      )
      .all()
  )
    return users

def google_login():

    # 1. Generate a random state
    state = secrets.token_urlsafe(32)

    # 2. Generate PKCE code verifier
    code_verifier = secrets.token_urlsafe(64)

    # 3. Generate code challenge from verifier
    code_challenge = base64.urlsafe_b64encode(
        hashlib.sha256(code_verifier.encode()).digest()
    ).decode().rstrip("=")

    # 4. Prepare Google authorization parameters
    params = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }

    # 5. Create Google authorization URL
    url = (
        "https://accounts.google.com/o/oauth2/v2/auth?"
        + urlencode(params)
    )

    # 6. Redirect browser to Google
    response = RedirectResponse(url)

    # 7. Store state and verifier temporarily
    response.set_cookie(
        key="oauth_state",
        value=state,
        httponly=True,
        secure=False,  # Change to True in production with HTTPS
        samesite="lax",
        max_age=600,
        path="/user/google",
    )

    response.set_cookie(
        key="oauth_code_verifier",
        value=code_verifier,
        httponly=True,
        secure=False,  # Change to True in production with HTTPS
        samesite="lax",
        max_age=600,
        path="/user/google",
    )

    return response

def google_callback(
    request: Request,
    code: str,
    state: str,
    db: Session
):

    # 1. Get the cookies
    saved_state = request.cookies.get("oauth_state")
    code_verifier = request.cookies.get("oauth_code_verifier")

    # 2. Validate state
    if not saved_state or not secrets.compare_digest(state, saved_state):
        raise HTTPException(
            status_code=400,
            detail="Invalid OAuth state"
        )

    if not code_verifier:
        raise HTTPException(
            status_code=400,
            detail="PKCE verifier missing"
        )

    # 3. Exchange authorization code for Google tokens
    token_url = "https://oauth2.googleapis.com/token"

    token_data = {
        "client_id": settings.GOOGLE_CLIENT_ID,
        "client_secret": settings.GOOGLE_CLIENT_SECRET,
        "code": code,
        "grant_type": "authorization_code",
        "redirect_uri": settings.GOOGLE_REDIRECT_URI,
        "code_verifier": code_verifier,
    }

    try:
        token_response = httpx.post(
            token_url,
            data=token_data,
            timeout=15.0
        )
        token_response.raise_for_status()
        tokens = token_response.json()

    except httpx.HTTPError:
        raise HTTPException(
            status_code=400,
            detail="Google token exchange failed"
        )

    # 4. Get and verify Google ID token
    google_id_token = tokens.get("id_token")

    if not google_id_token:
        raise HTTPException(
            status_code=400,
            detail="Google ID token missing"
        )

    try:
        user_info = id_token.verify_oauth2_token(
            google_id_token,
            GoogleRequest(),
            settings.GOOGLE_CLIENT_ID
        )

    except ValueError:
        raise HTTPException(
            status_code=401,
            detail="Invalid Google ID token"
        )

    # 5. Extract Google user information
    google_sub = user_info.get("sub")
    email = user_info.get("email")
    email_verified = user_info.get("email_verified")
    username = user_info.get("name") or (email.split("@")[0] if email else None)

    if not google_sub or not email or not email_verified:
        raise HTTPException(
            status_code=400,
            detail="Google account email is missing or not verified"
        )

    # 6. Find user using Google's unique ID
    user = db.query(UserModel).filter(
        UserModel.google_sub == google_sub
    ).first()

    # 7. If Google account is new, create a user
    if not user:

        # Do not automatically link an existing password account
        existing_user = db.query(UserModel).filter(
            UserModel.email == email
        ).first()

        if existing_user:
            raise HTTPException(
                status_code=409,
                detail="An account with this email already exists. Log in with your password first."
            )

        user = UserModel(
            username=username,
            email=email,
            google_sub=google_sub,
            hash_password=None
        )

        db.add(user)
        db.commit()
        db.refresh(user)

    # 8. Generate NexusChat JWT
    expiry = datetime.now(timezone.utc) + timedelta(
        minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES
    )

    app_token = jwt.encode(
        {
            "_id": user.id,
            "exp": expiry
        },
        settings.SECRET_KEY,
        algorithm=settings.ALGORITHM
    )

    # 9. Return your application's JWT
    response = RedirectResponse(
    url=f"{settings.FRONTEND_URL}#access_token={app_token}",
    status_code=302
    )
    # 10. Remove temporary OAuth cookies
    response.delete_cookie(
        "oauth_state",
        path="/user/google"
    )
    response.delete_cookie(
        "oauth_code_verifier",
        path="/user/google"
    )

    return response