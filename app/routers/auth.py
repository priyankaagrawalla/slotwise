from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.errors import ConflictError
from app.core.rate_limit import limit_by_ip
from app.core.security import create_access_token, hash_password, verify_password
from app.database.session import get_db
from app.models.user import User
from app.schemas.auth import Token
from app.schemas.user import UserCreate, UserOut

router = APIRouter(prefix="/auth", tags=["auth"])

# Hash of a throwaway password: verifying against it when the email is
# unknown makes a failed login take as long as a real one, so response
# time can't be used to find out which emails are registered.
_DUMMY_HASH = hash_password("timing-equaliser-not-a-real-password")


@router.post("/register", response_model=UserOut, status_code=status.HTTP_201_CREATED)
def register(user_in: UserCreate, db: Session = Depends(get_db)):
    # role is never taken from the request body -> always defaults to
    # UserRole.USER (see models/user.py). Nobody can self-register as admin.
    user = User(email=user_in.email, hashed_password=hash_password(user_in.password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        # The unique index on email is the real check - a "SELECT first"
        # alone would let two simultaneous sign-ups through.
        db.rollback()
        raise ConflictError("Email already registered")
    db.refresh(user)
    return user


@router.post(
    "/login",
    response_model=Token,
    dependencies=[Depends(limit_by_ip("login", "rate_limit_login_per_minute"))],
)
def login(form_data: OAuth2PasswordRequestForm = Depends(), db: Session = Depends(get_db)):
    # OAuth2PasswordRequestForm names the field "username" by spec,
    # we just treat that value as the email.
    user = db.query(User).filter(User.email == form_data.username).first()
    password_ok = verify_password(
        form_data.password, user.hashed_password if user else _DUMMY_HASH
    )
    if not user or not password_ok:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    access_token = create_access_token(subject=str(user.id))
    return Token(access_token=access_token)


@router.get("/me", response_model=UserOut)
def read_current_user(current_user: User = Depends(get_current_user)):
    return current_user
