from datetime import datetime
from typing import Annotated
from pydantic import BaseModel, ConfigDict, Field, EmailStr, StringConstraints, field_validator, model_validator


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]

class BaseUser(BaseModel):
    email : EmailStr = Field( max_length=255)
    firstname: Name
    lastname: Name

# schems.py: UpdateUser больше не наследует BaseUser
class UpdateUser(BaseModel):
    email: EmailStr | None = Field(default=None, max_length=255)
    firstname: Name | None = None
    lastname: Name | None = None

    @field_validator("email")
    @classmethod
    def lower_email(cls, v):
        return v.lower() if v else v

    @model_validator(mode="after")
    def no_explicit_nulls(self):
        for f in self.model_fields_set:
            if getattr(self, f) is None:
                raise ValueError(f"{f} cannot be null")
        return self

class UserIn(BaseUser):
    password: str = Field( min_length=8, max_length=128)
    password_repeat: str


    @field_validator("email")
    @classmethod
    def email_validation(cls, value: str) -> str:
        result = value.lower()
        return result

    @field_validator("password")
    @classmethod
    def validate_password(cls, value: str) -> str:
        if not any(char.isdigit() for char in value):
            raise ValueError("Password must contain at least one digit.")
        if not any(char.isupper() for char in value):
            raise ValueError("Password must contain at least one uppercase letter.")
        return value

    @model_validator(mode="after")
    def passwords_match(self):
        if self.password != self.password_repeat:
            raise ValueError("Passwords do not match.")
        return self

class UserOut(BaseUser):
    model_config = ConfigDict(from_attributes=True)
    id: int


class DocumentBase(BaseModel):
    title: str = Field(min_length=1, max_length=128)
    content: str | None = None


class DocumentCreate(DocumentBase):
    pass

class DocumentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    title: str
    created_at: datetime

class llmContentSchems(BaseModel):
    content: str = Field(min_length=1, max_length=500)
    session_id: str 

class Token(BaseModel):
    access_token: str
    token_type: str
class UserLogin(BaseModel):
    email: EmailStr
    password: str