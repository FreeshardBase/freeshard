# DO NOT MODIFY - copied from freeshard-controller

import datetime
import uuid

from pydantic import BaseModel


class TransactionalEmailLogDb(BaseModel):
    id: int
    token_id: uuid.UUID | None
    sent_at: datetime.datetime
    recipient: str
    subject: str
