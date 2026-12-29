"""Standalone FastAPI authentication service.

Provides authentication endpoints for the chatbot application using
PostgreSQL for user storage and Auth.js for session management.
"""

from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Depends, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from typing import Optional, Dict, Any
import os
import asyncpg
import json
import logging

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Database configuration
POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "db")
POSTGRES_PORT = int(os.environ.get("POSTGRES_PORT", "5432"))
POSTGRES_DB = os.environ.get("POSTGRES_DB", "auth")
POSTGRES_USER = os.environ.get("POSTGRES_USER", "auth_app")
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "")

# Read password from secret file if available
def _read_secret_file(path: str) -> str:
    try:
        with open(path, "r") as f:
            return f.read().strip()
    except (OSError, IOError):
        return ""

if not POSTGRES_PASSWORD:
    POSTGRES_PASSWORD = _read_secret_file("/run/secrets/auth-postgres-password")

# Auth configuration
SECRET_KEY = os.environ.get("SECRET_KEY", "")
if not SECRET_KEY:
    SECRET_KEY = _read_secret_file("/run/secrets/chatbot-auth-secret")
if not SECRET_KEY:
    SECRET_KEY = "your-secret-key-change-this"
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.environ.get("ACCESS_TOKEN_EXPIRE_MINUTES", "30"))

# Database connection pool
db_pool: Optional[asyncpg.Pool] = None


# Models
class UserCreate(BaseModel):
    email: str = Field(..., description="User email address")
    password: str = Field(..., min_length=6, description="User password")


class UserLogin(BaseModel):
    email: str = Field(..., description="User email address")
    password: str = Field(..., description="User password")


class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"


class TokenData(BaseModel):
    email: Optional[str] = None


# Startup/shutdown
async def get_pool():
    global db_pool
    if db_pool is None:
        db_pool = await asyncpg.create_pool(
            host=POSTGRES_HOST,
            port=POSTGRES_PORT,
            database=POSTGRES_DB,
            user=POSTGRES_USER,
            password=POSTGRES_PASSWORD,
            min_size=1,
            max_size=10,
        )
    return db_pool


async def close_pool():
    global db_pool
    if db_pool:
        await db_pool.close()
        db_pool = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Startup
    logger.info("Starting auth service...")
    await get_pool()
    yield
    # Shutdown
    logger.info("Shutting down auth service...")
    await close_pool()


# Create FastAPI app
app = FastAPI(
    title="Chatbot Authentication Service",
    description="Standalone authentication service for the chatbot application",
    version="1.0.0",
    lifespan=lifespan,
)

# Add CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:3000", "http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="api/token")


# Helper functions
async def verify_user(email: str, password: str) -> Optional[Dict[str, Any]]:
    """Verify a user's credentials against the database."""
    import bcrypt

    pool = await get_pool()
    async with pool.acquire() as conn:
        user = await conn.fetchrow(
            'SELECT id, email, password, "isAuthorized" FROM "User" WHERE email = $1', email
        )
        if user and user["password"]:
            try:
                if bcrypt.checkpw(password.encode("utf-8"), user["password"].encode("utf-8")):
                    return {
                        "id": str(user["id"]),
                        "email": user["email"],
                        "isAuthorized": user["isAuthorized"],
                    }
            except ValueError:
                pass
    return None


async def get_user_from_token(token: str) -> Optional[Dict[str, Any]]:
    """Decode and validate a JWT token."""
    import jwt
    from jwt.exceptions import ExpiredSignatureError, InvalidTokenError
    
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        return payload
    except (ExpiredSignatureError, InvalidTokenError):
        return None


# API Routes
@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {"status": "healthy"}


@app.post("/api/register", response_model=Token)
async def register(user_create: UserCreate):
    """Register a new user."""
    pool = await get_pool()
    async with pool.acquire() as conn:
        # Check if user already exists
        existing = await conn.fetchrow(
            "SELECT id FROM \"User\" WHERE email = $1", user_create.email
        )
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered",
            )
        
        # Hash password
        import bcrypt
        hashed_password = bcrypt.hashpw(
            user_create.password.encode("utf-8"), bcrypt.gensalt()
        ).decode("utf-8")
        
        # Create user
        result = await conn.fetchrow(
            """INSERT INTO "User" (email, password, isAuthorized, createdAt, updatedAt)
               VALUES ($1, $2, $3, NOW(), NOW())
               RETURNING id, email, isAuthorized""",
            user_create.email,
            hashed_password,
            False,  # New users are not authorized by default
        )
        
        logger.info(f"User registered: {user_create.email}")
        access_token = await create_access_token(
            data={"sub": result["email"]}
        )
        return {"access_token": access_token, "token_type": "bearer"}


@app.post("/api/login", response_model=Token)
async def login(user_login: UserLogin):
    """Login with email and password."""
    user = await verify_user(user_login.email, user_login.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    
    access_token = await create_access_token(data={"sub": user["email"]})
    return {"access_token": access_token, "token_type": "bearer"}


class VerifyResponse(BaseModel):
    id: str
    email: str
    isAuthorized: bool


@app.post("/api/verify", response_model=VerifyResponse)
async def verify(user_login: UserLogin):
    """Verify credentials and return user profile (for NextAuth integration)."""
    user = await verify_user(user_login.email, user_login.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    if not user.get("isAuthorized"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not authorized",
        )
    return VerifyResponse(
        id=user["id"],
        email=user["email"],
        isAuthorized=user["isAuthorized"],
    )


async def create_access_token(data: Dict[str, Any], expires_minutes: Optional[int] = None) -> str:
    """Create a JWT access token."""
    import jwt
    
    to_encode = data.copy()
    expire = expires_minutes or ACCESS_TOKEN_EXPIRE_MINUTES
    from datetime import datetime, timedelta
    now = datetime.utcnow()
    expire = now + timedelta(minutes=expire)
    to_encode.update({"exp": expire})
    
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt


@app.get("/api/users/me")
async def get_current_user(token: str = Depends(oauth2_scheme)):
    """Get an authorized user's information from the JWT and User database."""
    payload = await get_user_from_token(token)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
        )
    email = payload.get("sub")
    if not isinstance(email, str) or not email:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
        )
    pool = await get_pool()
    async with pool.acquire() as conn:
        user = await conn.fetchrow(
            'SELECT id, email, "isAuthorized" FROM "User" WHERE email = $1',
            email,
        )
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
        )
    if not user["isAuthorized"]:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not authorized",
        )
    return {"email": user["email"], "id": str(user["id"])}


@app.post("/api/token", response_model=Token)
async def login_for_access_token(form_data: OAuth2PasswordRequestForm = Depends()):
    """OAuth2 token endpoint."""
    user = await verify_user(form_data.username, form_data.password)
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
    access_token = await create_access_token(data={"sub": user["email"]})
    return {"access_token": access_token, "token_type": "bearer"}


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("AUTH_SERVICE_PORT", "8002"))
    uvicorn.run(app, host="0.0.0.0", port=port)