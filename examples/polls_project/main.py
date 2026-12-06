from fastapi import FastAPI
from obox import Obox

app = FastAPI()
obox = Obox()
app.include_router(obox.router)
