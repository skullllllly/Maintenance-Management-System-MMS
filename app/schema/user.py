from datetime import datetime 
from pydantic import BaseModel ,ConfigDict,EmailStr,Field ,model_validator
from app.schema.role import RoleRead

from app.schema.coordinates import Latitude,Longitude

class UserBase(BaseModel):
    full_name: str =Field(min_length=2,max_length=100)
    email:EmailStr
    phone_number:str =Field(min_length=8,max_length=20)
    id_role:int 
    is_active:bool=True

class UserCreate(UserBase):

    password:str =Field(min_length=8,max_length=200)
    latitude: Latitude | None = None
    longitude: Longitude | None = None

    @model_validator(mode="after")
    def validate_coordinate_pair(self):
        if (self.latitude is None) != (self.longitude is None):
            raise ValueError("latitude and longitude must be provided together")
        return self

class UserLogin(BaseModel):
    email:EmailStr
    password:str = Field(...,min_length=8,max_length=200)


class UserUpdate(BaseModel):
    full_name:str|None =Field(default=None ,min_length=2,max_length=100)
    email:EmailStr |None =None
    phone_number:str |None =Field(default=None,min_length=2,max_length=20)
    id_role:int |None=None 
    is_active:bool |None =None 
    password:str|None=Field(default=None,min_length=8,max_length=200)
    latitude: Latitude | None = None
    longitude: Longitude | None = None

class UserRead(UserBase):
    """safe response :hash is never included """
    model_config=ConfigDict(from_attributes=True)

    user_id:int
    created_at:datetime
    updated_at:datetime
    role:RoleRead

class TechnicianLocationRead(BaseModel):
    """Return only from an endpoint authorized to access technician locations."""

    model_config = ConfigDict(from_attributes=True)

    user_id: int
    latitude: Latitude | None
    longitude: Longitude | None