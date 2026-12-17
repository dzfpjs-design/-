"""Check media time independently of server arrival time for continuous reads.

The source clock is relative. It cannot establish a wall-clock fire onset.
Only completed batches belong in the persisted progress record.
"""
from collections import deque
from hashlib import sha256
from struct import Struct

HEADER = Struct('>qI')
UNKNOWN = -(1<<63)


class Capture(list):
    def __init__(self):
        super().__init__()
        self.media=[]


class Timeline:
    def __init__(self):
        self.data=dict(samples=0, missing=0, gaps=0, resets=0, max_receive_ms=0,
                       max_media_ms=0, withheld=0)
        self.recent=deque(maxlen=32)
        self.previous=None

    def before(self, batch, window):
        data=self.data
        self.broken=False
        for (stamp,_),(pts,ordinal) in zip(batch,batch.media,strict=True):
            at=stamp.isoformat()
            if not data['samples']:
                data.update(first=at,first_pts_us=None if pts==UNKNOWN else pts)
            data.update(last=at,last_pts_us=None if pts==UNKNOWN else pts,
                        samples=data['samples']+1,decoded_through=ordinal)
            if pts==UNKNOWN:
                data['missing']+=1
                self.broken=True
            if self.previous:
                prev,old,num=self.previous
                elapsed=round((stamp-prev).total_seconds()*1000000)
                data['max_receive_ms']=max(data['max_receive_ms'],round(elapsed/1000))
                valid=UNKNOWN not in (pts,old)
                if valid:
                    data['max_media_ms']=max(data['max_media_ms'],round((pts-old)/1000))
                if ordinal<=num or elapsed<=0 or (valid and pts<=old):
                    self.broken=True
                    data['resets']+=1
                elif elapsed>2000000 or (valid and pts-old>2000000):
                    self.broken=True
                    data['gaps']+=1
            self.previous=stamp,pts,ordinal
        if self.broken:
            self.recent.clear()
            window.pop('history',None)

    def after(self, batch, results, window):
        if self.broken:
            window.pop('history',None)
        for (stamp,jpeg),(pts,ordinal),result in zip(batch,batch.media,results,strict=True):
            result['media_clock']=dict(pts_us=None if pts==UNKNOWN else pts,ordinal=ordinal)
            match=result.get('temporal_review')
            if match:
                prior=next(((t,u) for t,u,digest in self.recent if digest==match['prior_sha']
                            and t.isoformat()==match['earlier']),None)
                if prior and not self.broken:
                    media=pts-prior[1]
                    elapsed=round((stamp-prior[0]).total_seconds()*1000000)
                    if 2000000<=media<=6000000 and abs(media-elapsed)<=500000:
                        match['media_interval_us']=media
                        continue
                result.pop('temporal_review')
                self.data['withheld']+=1
        if not self.broken:
            self.recent.extend((t,pts,sha256(jpeg).hexdigest())
                               for (t,jpeg),(pts,_) in zip(batch,batch.media,strict=True))
