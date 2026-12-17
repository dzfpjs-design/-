"""Fetch only the 2 km cloud blocks needed for a bounded offline comparison."""
from datetime import datetime
from hashlib import sha256
from io import RawIOBase
from pathlib import Path
from urllib.request import Request, urlopen

from scripts.fire_satellite_match import AHI, DIGESTS, _store

# NOAA full disks are 125+ MB each. Pin their S3 object identities and read
# verified byte ranges through the read-only HDF5 file-object driver.
OBJECTS = {
    '201912301300': ('7c838a94cdf79673a6b014149f4eae0f', 132564499),
    '202001011250': ('33d392a218a001b15a0c455599332715', 134852141),
    '202001031240': ('b8d46531b376fed3d0026ac664ec0396', 129840475),
}
BLOCK = 65536
PAGES = {
    '201912301300': (
        '0 2 5 9 10 1699 1700 1701 1711 1712 1714 1725 1731 1732 1739 1740 1750 1755 1771 1783 1794 1795 1798 1808 1818 1826 1827 1837 1857 1858',
        '75d95d56e0294620369ed6650b1c7942417e264119fa48fbd2a0e50bfb841cfd'),
    '202001011250': (
        '0 2 5 9 10 1729 1730 1740 1741 1742 1744 1755 1763 1764 1765 1772 1773 1782 1783 1788 1801 1802 1814 1825 1828 1829 1839 1857 1867 1868 1872 1889 1890',
        '5d04dd76482838cc612cd10f198c13fb8c05eeb915b05b5a7fbfc4e72bcbd861'),
    '202001031240': (
        '0 2 5 9 10 1666 1667 1677 1678 1680 1692 1700 1701 1708 1709 1719 1724 1752 1763 1777 1785 1786 1795 1796 1805 1806 1810 1825 1826',
        '49fa5ece3775317a63bb3617f0236c663de5e70253eba7a2f9c6903d153a9d5f'),
}
FILES = {
    '2019-12-30-13.png':
        'b97956a11f238cb57931b3c1bb46d0e78f8e857b61b073f368bee0baddccd0dc',
    '2019-12-30-14.png':
        'ebbf49b935fdb2402ffd61f321054e2d2c845298069a63daf3c302f0635aaff2',
    '2020-01-01-13.png':
        '39f3b7b92d6072511124dddbf770392ea7944fb7f90ecfb6dd6e6373916cb066',
    '2020-01-01-14.png':
        '2decbc73d8a6e34ea4a122b6b082e189a829dccfa47dcdeadd019ee0b153758a',
    '2020-01-03-13.png':
        '3c4af42c519d6386610171d3ba916e3e0d1e5a11f3b1a4bd2b6c75880ea4e6a9',
    '2020-01-03-14.png':
        '5175370824a20d25e508e4c3942db23948fb42910afd1934714da6d6c04d4422',
    'HS_H08_20200101_1230_B07_FLDK_R20_S0910.DAT.bz2':
        'f771c1f8bd406ae6d79448819b0c1b519c1ca8296a4df7546151a34e66ad9415',
    'HS_H08_20200101_1230_B13_FLDK_R20_S0910.DAT.bz2':
        'f36a770bde28010281c4cd7931f4b5273f546268c4d38353e1ea1bc252fb573f',
    'HS_H08_20200101_1240_B07_FLDK_R20_S0910.DAT.bz2':
        'b566184dcdea1c153f121c84b00386f620e21ebf957f101825d2c0f806cad72a',
    'HS_H08_20200101_1240_B13_FLDK_R20_S0910.DAT.bz2':
        '970c119ee1041438ee5d6683a39558d25aa96a5f850869fd58b37579b49e4d61',
    'HS_H08_20200101_1250_B07_FLDK_R20_S0910.DAT.bz2':
        '9c7fee27f07815f0e64fcf77742670e488e9bf132b328eb82210c7ee49350f3f',
    'HS_H08_20200101_1250_B13_FLDK_R20_S0910.DAT.bz2':
        '1803931dd801cbe6c8fd1dfd3f7b2c9124904a22d5f35759291d06f3bd109fb3',
    'HS_H08_20200103_1220_B07_FLDK_R20_S0910.DAT.bz2':
        'f2895251e0ed6b478987ec1d714e3ed913d20172b0bc9a48cd97ea8d1841dc2c',
    'HS_H08_20200103_1220_B13_FLDK_R20_S0910.DAT.bz2':
        '4030b671d57c0f196ff7acb7494e5b400936b0bbd4154b40d6d093bca6dd9d50',
    'HS_H08_20200103_1230_B07_FLDK_R20_S0910.DAT.bz2':
        'adabaa562c9f4a7e3009746a0f092e00ec7d236f030af3eed9e7532b8bf1cfb2',
    'HS_H08_20200103_1230_B13_FLDK_R20_S0910.DAT.bz2':
        '8b3a482e83b5fbd58515e97a564c98ed24df489b0ab5dfdf1ce084b90b851563',
    'HS_H08_20200103_1240_B07_FLDK_R20_S0910.DAT.bz2':
        '09b8b8e22ca55d0fd5392463b953a99139457c21656e3180381634721d91e048',
    'HS_H08_20200103_1240_B13_FLDK_R20_S0910.DAT.bz2':
        'c8cc66d09301fc181b57f1e6578d4f2b2e6fa538cf0e54e57ff82957f81ec30a',
    'cloud_f.xml':
        '2c6b94b2ac521a4bf5056e84d71fc37d22b71f8217d7838031c73f1c7e3c6760',
    'land.zip':
        '1926c621afd6ac67c3f36639bb1236134a48d82226dc675d3e3df53d02d2a3de',
}


class CloudFile(RawIOBase):
    def __init__(self, cache, key, online=False):
        self.etag, self.size = OBJECTS[key]
        stamp = datetime.strptime(key, '%Y%m%d%H%M')
        self.url = ('https://noaa-himawari8.s3.amazonaws.com/AHI-L2-FLDK-Clouds/'
                    + stamp.strftime('%Y/%m/%d/%H%M/Himawari8_AHI_FLDK_%Y%j_%H%M_00_CLOUD_MASK_EN.nc'))
        self.root = Path(cache) / key
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.online, self.offset, self.blocks = online, 0, {}
        pages, expected = PAGES[key]
        data = sha256()
        for index in pages.split():
            data.update(self._block(BLOCK*int(index)))
        self.online = False
        if data.hexdigest() != expected:
            raise ValueError('云产品分块校验失败')

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.offset

    def seek(self, offset, whence=0):
        self.offset = (0, self.offset, self.size)[whence] + offset
        if self.offset < 0:
            raise ValueError('云产品文件定位越界')
        return self.offset

    def _block(self, start):
        if start in self.blocks:
            return self.blocks[start]
        if not self.online and start not in {int(p)*BLOCK for p in PAGES[self.root.name][0].split()}:
            raise ValueError('云产品读取位置超出核验区域')
        if len(self.blocks) >= 100:
            raise ValueError('云产品分块超出预设范围')
        path = self.root / f'{start}.bin'
        end = min(self.size-1, start+BLOCK-1)
        expected = end-start+1
        if not path.exists() and self.online:
            req = Request(self.url, headers={'Range': f'bytes={start}-{end}', 'If-Match': f'"{self.etag}"'})
            with urlopen(req, timeout=30) as res:
                if (res.status != 206 or res.headers.get('Content-Range') != f'bytes {start}-{end}/{self.size}'
                        or res.headers['ETag'] != f'"{self.etag}"'):
                    raise ValueError('云产品版本或文件范围不符')
                raw = res.read(expected+1)
            if len(raw) != expected:
                raise ValueError('云产品分块缺失')
            _store(path, raw)
        with path.open('rb') as f:
            raw = f.read(expected+1)
        if len(raw) != expected:
            raise ValueError('云产品分块损坏')
        self.blocks[start] = raw
        return raw

    def readinto(self, buf):
        count = 0
        while count < len(buf) and self.offset < self.size:
            pos = self.offset % BLOCK
            block = self._block(self.offset-pos)
            n = min(len(buf)-count, len(block)-pos)
            buf[count:count+n] = block[pos:pos+n]
            count += n
            self.offset += n
        return count


def subset(directory, key, online=False):
    import h5py
    result = {}
    with CloudFile(directory, key, online) as obj, h5py.File(obj, 'r') as f:
        for name in ('Latitude', 'Longitude', 'CloudMask', 'CloudMaskQualFlag', 'CloudProbability'):
            dataset = f[name]
            if dataset.shape != (5500, 5500):
                raise ValueError('云产品网格不匹配')
            for y in (4400, 4600):
                for x in (3000, 3200):
                    part = dataset[y:y+200, x:x+200]
                    result[name, x, y] = part
    return result


def hsd(day, slot, band):
    name = f'HS_H08_{day}_{slot}_B{band:02}_FLDK_R20_S0910.DAT.bz2'
    date = datetime.strptime(day, '%Y%m%d').strftime('%Y/%m/%d')
    return dict(name=name, url=f'{AHI}/{date}/{slot}/{name}', sha256=(DIGESTS | FILES)[name])


def _local(directory, name, online):
    gibs = 'https://gibs.earthdata.nasa.gov'
    if name == 'land.zip':
        url = 'https://naturalearth.s3.amazonaws.com/110m_physical/ne_110m_land.zip'
    elif name == 'cloud_f.xml':
        url = gibs+'/colormaps/v1.3/MODIS_Cloud_Fraction.xml'
    else:
        url = (gibs+'/wmts/epsg4326/best/MODIS_Terra_Cloud_Fraction_Night/default/'
               + name[:10] + '/2km/5/' + name[11:13] + '/36.png')
    path = directory / name
    if not path.exists() and online:
        with urlopen(url, timeout=30) as res:
            raw = res.read(1_000_000)
        if sha256(raw).hexdigest() != FILES[name]:
            raise ValueError('辅助资料下载校验失败')
        _store(path, raw)
    with path.open('rb') as f:
        if sha256(f.read(1_000_000)).hexdigest() != FILES[name]:
            raise ValueError('辅助资料版本已变化')
    return path


def terra_cloud(directory, day, online):
    from PIL import Image
    from xml.etree.ElementTree import parse
    palette = {tuple(map(int, item.get('rgb').split(','))): int(item.get('sourceValue'))
               for item in parse(_local(directory, 'cloud_f.xml', online)).iter('ColorMapEntry')
               if item.get('transparent') == 'false'}
    tiles = {}
    for r in (13, 14):
        with Image.open(_local(directory, f'{day}-{r}.png', online)) as image:
            if image.size != (512, 512):
                raise ValueError('NASA 云量网格不匹配')
            tiles[r] = image.convert('RGBA')

    def lookup(lat, lon):
        if not (-45 < lat <= -27 and 144 <= lon < 153):
            raise ValueError('超出 NASA 对照区域')
        row, v = divmod(int((90-lat)*512/9), 512)
        u = int((lon-144)*512/9)
        rgb = tiles[row].getpixel((u, v))
        return palette.get(rgb[:3]) if rgb[3] == 255 else None
    return lookup


def east_coast(directory, online):
    """Easternmost mainland or island crossing, coarse Natural Earth 1:110m."""
    from struct import unpack_from
    from zipfile import ZipFile
    with ZipFile(_local(directory, 'land.zip', online)) as archive:
        data = archive.read('ne_110m_land.shp')
    pos, edges = 100, []
    while pos < len(data):
        length = 2 * unpack_from('>i', data, pos+4)[0]
        pos += 8
        if unpack_from('<i', data, pos)[0] != 5:
            raise ValueError('海岸线数据类型不符合预期')
        xmin, ymin, xmax, ymax, parts, count = unpack_from('<ddddii', data, pos+4)
        if xmin < 155 and xmax > 140 and ymin < -34 and ymax > -39:
            spans = (*unpack_from(f'<{parts}i', data, pos+44), count)
            for a, b in zip(spans, spans[1:]):
                for i in range(a, b-1):
                    edges.append(unpack_from('<4d', data, pos+44+4*parts+16*i))
        pos += length

    def shore(lat):
        return max(x+(lat-y)*(u-x)/(v-y) for x, y, u, v in edges
                   if min(y, v) <= lat < max(y, v) and max(x, u) < 155)
    return shore
