"""Check media time independently of server arrival time for continuous reads.

The source clock is relative. It cannot establish a wall-clock fire onset.
Only completed batches belong in the persisted progress record.
"""
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from struct import Struct
import time
from typing import Callable

HEADER = Struct('>qI')
UNKNOWN = -(1<<63)
MAX_INTERVAL = timedelta(seconds=2)
MAX_INTERVAL_US = MAX_INTERVAL // timedelta(microseconds=1)


@dataclass(frozen=True)
class ReadPermit:
    """Map both reader and child decoder ticks to this reservation's DB clock."""
    validate: Callable
    deadline: float
    at: datetime
    tick: float

    def __call__(self):
        self.validate()

    def stamp(self, tick=None):
        return self.at+timedelta(seconds=(time.monotonic() if tick is None else tick)-self.tick)


def arrival_breaks(data, batch):
    """Indices starting a new stretch of video. Device PTS restart with each read."""
    cuts = set(getattr(batch, 'cuts', ()))
    deliveries = getattr(batch, 'deliveries', ())
    try:
        prior = datetime.fromisoformat(data['received_through'])
        previous = datetime.fromisoformat(data['analyzed_through']) if deliveries and 'analyzed_through' in data else prior
        if previous.utcoffset() is None or prior.utcoffset() is None or previous > prior:
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        # Old watches do not have a reliable last frame timestamp. Their
        # selected alarm photo may have preceded the end of a batch.
        previous = prior = None
        if data.get('sent') or data.get('review_photo') or data.get('plume'):
            cuts.add(0)
    for i,(stamp,_) in enumerate(batch):
        if previous is not None and not timedelta(0) < stamp-previous <= MAX_INTERVAL:
            cuts.add(i)
        if deliveries:
            if prior is not None and not timedelta(0) <= deliveries[i]-prior <= MAX_INTERVAL:
                cuts.add(i)
            prior = deliveries[i]
        previous = stamp
    return cuts


class Capture(list):
    def __init__(self):
        super().__init__()
        self.media=[]
        # With a timed decoder, the list itself holds the local decode times.
        # Retain complete pipe receipts separately for fencing and delay checks.
        self.deliveries=[]
        self.lookback_deliveries={}
        self.adjacent={}
        self.interval={}

    def prior_receipt(self, index, frame):
        stamp, _, _, ordinal = frame
        if self.deliveries:
            received = self.lookback_deliveries.get((stamp, ordinal))
            if (received is None or not stamp <= received <= self.deliveries[index]
                    or (index and received < self.deliveries[index-1])):
                raise ValueError('Missing or invalid prior frame receipt')
            return received

    def insert_recovered(self, index, frame, results, result):
        """Supplemental analysis runs after the primary timeline is counted."""
        stamp, raw, pts, ordinal = frame
        received = self.prior_receipt(index, frame)
        if received is not None:
            result['reader_received_at'] = received.isoformat()
            self.deliveries.insert(index, received)
        self.insert(index, (stamp, raw))
        self.media.insert(index, (pts, ordinal))
        results.insert(index, result)


class Timeline:
    def __init__(self):
        self.data=dict(samples=0, missing=0, gaps=0, resets=0, max_receive_ms=0,
                       max_media_ms=0, withheld=0)
        self.recent=deque(maxlen=32)
        self.previous=None
        self.delivered=None
        self.last_pts=None

    def _changes(self,batch):
        prior,known = self.previous,self.last_pts
        delivered = self.delivered
        if batch.deliveries and len(batch.deliveries) != len(batch):
            raise ValueError('Incomplete camera receipt times')
        changes = {}
        for i,((stamp,_),(pts,ordinal)) in enumerate(zip(batch,batch.media,strict=True)):
            arrival = batch.deliveries[i] if batch.deliveries else stamp
            if arrival < stamp:
                raise ValueError('Camera receipt precedes local decode')
            if prior:
                prev,_,num = prior
                delta = pts-known if pts!=UNKNOWN and known is not None else None
                if ordinal<=num or stamp<=prev or (delta is not None and delta<=0) or arrival < delivered:
                    changes[i] = 'resets'
                elif (stamp-prev>MAX_INTERVAL or arrival-delivered>MAX_INTERVAL
                      or (delta is not None and delta>MAX_INTERVAL_US)):
                    changes[i] = 'gaps'
            delivered = arrival
            if pts!=UNKNOWN:
                known=pts
            prior=stamp,pts,ordinal
        return changes

    def sections(self,batch):
        """An earlier peak must not displace a later alarm across a time break."""
        if isinstance(batch, Capture):
            cuts = set(self._changes(batch))
            # An absent PTS cannot corroborate smoke on either side. Still
            # score the untimed frames, and start fresh with the first valid
            # one instead of discarding the remainder of this capture batch.
            for i in range(1, len(batch.media)):
                if (batch.media[i-1][0] == UNKNOWN) != (batch.media[i][0] == UNKNOWN):
                    cuts.add(i)
        else:
            cuts = arrival_breaks({}, batch)
        start = 0
        for end in sorted(i for i in cuts if i) + [len(batch)]:
            if not start and end==len(batch):
                yield batch
            elif isinstance(batch,Capture):
                part=Capture()
                part.extend(batch[start:end])
                part.media=batch.media[start:end]
                part.deliveries=batch.deliveries[start:end]
                part.lookback_deliveries=batch.lookback_deliveries
                part.adjacent={n:batch.adjacent[n] for _,n in part.media if n in batch.adjacent}
                part.interval={n:batch.interval[n] for _,n in part.media if n in batch.interval}
                yield part
            else:
                yield batch[start:end]
            start=end

    def before(self, batch, window):
        data=self.data
        self.has_origin = bool(window.get('area',{}).get('origin'))
        self.broken=False
        changes = self._changes(batch)
        batch.cuts = set(changes)
        for i,((stamp,_),(pts,ordinal)) in enumerate(zip(batch,batch.media,strict=True)):
            at=stamp.isoformat()
            arrival = batch.deliveries[i] if batch.deliveries else stamp
            if batch.deliveries:
                delay = (arrival-stamp)//timedelta(microseconds=1)
                data['decode_samples'] = data.get('decode_samples', 0) + 1
                data['decode_wait_us'] = data.get('decode_wait_us', 0) + delay
                data['max_decode_wait_us'] = max(data.get('max_decode_wait_us', 0), delay)
                data['last_received_at'] = arrival.isoformat()
            if not data['samples']:
                data.update(first=at,first_pts_us=None if pts==UNKNOWN else pts)
            data.update(last=at,last_pts_us=None if pts==UNKNOWN else pts,
                        samples=data['samples']+1,decoded_through=ordinal)
            if pts==UNKNOWN:
                data['missing']+=1
                self.broken=True
            else:
                if self.last_pts is not None:
                    data['max_media_ms']=max(data['max_media_ms'],round((pts-self.last_pts)/1000))
                self.last_pts=pts
            if self.previous:
                prev,_,_=self.previous
                elapsed=(arrival-self.delivered)//timedelta(microseconds=1)
                data['max_receive_ms']=max(data['max_receive_ms'],round(elapsed/1000))
                if batch.deliveries:
                    data['max_decode_ms'] = max(data.get('max_decode_ms', 0),
                                                 round((stamp-prev).total_seconds()*1000))
                if i in changes:
                    self.broken=True
                    data[changes[i]]+=1
            self.previous=stamp,pts,ordinal
            self.delivered=arrival
        if self.broken:
            self.recent.clear()
            window.pop('history',None)

    def after(self, batch, results, window):
        if self.broken:
            window.pop('history',None)
            if window.get('area',{}).get('origin') and not self.has_origin:
                # Never install the first reference from an untimed section.
                window['area'] = {}
                for result in results:
                    result.pop('view_stable',None)
                    result.pop('temporal_review',None)
                    result['view_check'] = 'unconfirmed'
            elif window.get('area',{}).get('origin'):
                # A jump or a run of absent PTS cannot certify the old view.
                # Keep alarms but require a fresh comparison on timed images.
                from .fire_area_guard import withhold
                window['area']['reconnecting'] = True
                withhold(results)
        for i,((stamp,jpeg),(pts,ordinal),result) in enumerate(zip(batch,batch.media,results,strict=True)):
            if batch.deliveries:
                result['reader_received_at'] = batch.deliveries[i].isoformat()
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
