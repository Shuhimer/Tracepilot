from smoke import app, db
from io import BytesIO
import base64
import os
import tempfile

os.environ["BLOB_ROOT"] = tempfile.mkdtemp(prefix="tracepilot-upload-test-")
headers={'Origin':'https://test','Authorization':'Basic '+base64.b64encode(b'alice:pw').decode()}
c=app.test_client()
loc=c.post('/storage',headers=headers,data={'name':'Version test'}).location
def upload(content, token=None):
 import json
 return c.post(loc+'/files',headers=headers,data={'file':(BytesIO(content),'report.csv'),'replacements':json.dumps({'report.csv':token} if token else {})})
assert upload(b'first').status_code==302
def check():
 return c.post(loc+'/files/check',headers=headers,json={'paths':['report.csv']}).json['conflicts']['report.csv']
a=check();b=check()
assert upload(b'forbidden').status_code==409
assert upload(b'second',a).status_code==302
assert upload(b'stale',b).status_code==409
assert c.get(loc+'/download?path=report.csv',headers=headers).data==b'second'
print('version conflict and authorized replacement passed')
