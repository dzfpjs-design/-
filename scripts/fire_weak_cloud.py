"""Exact NOAA mask and independent NASA cloud fraction for the missed-source audit."""
from datetime import datetime
from hashlib import sha256
from urllib.request import urlopen
from xml.etree.ElementTree import parse

from scripts.fire_cloud_sources import BLOCK, CloudFile, _local, _store

OBJECTS = {
    '201912291220': ('6c06ab73c5f6bcd50768889ef3fb0477', 131642516),
    '202001021510': ('3f415f6f93e593f7526c15152c8fff15', 134029200),
}
PAGES = {
    '201912291220': (
        '0 2 5 9 1686 1687 1688 1697 1698 1699 1701 1712 1722 1727 1728 1729 1738 1739 1744 1745 1759 1760 1761 1772 1783 1786 1787 1798 1802 1808 1817 1818 1827 1828 1833 1848 1849',
        '978b988dc0fd93096c3fd106548cb274fba8a9e23dbe7fe56ab49300cd20acb1'),
    '202001021510': (
        '0 2 5 9 10 1683 1708 1717 1718 1728 1729 1730 1732 1744 1756 1762 1763 1772 1773 1774 1793 1794 1795 1808 1819 1822 1823 1834 1841 1842 1850 1851 1860 1861 1862 1865 1866 1878 1879 1880',
        'c93045c7b78ad111576d9836460c65c80ebe43a5811b7decf2d0353a60e9b411'),
}
TILES = {
    '2019-12-29-13.png': 'c8504a6d2fd3c694264d029c4f00dcaa1555cf199b1b1532826c8b3f087ba398',
    '2019-12-29-14.png': 'bc2c5eb0c589a951fae5150c0e4f39b0688abc2a745931899cdc862ed2421af3',
    '2020-01-02-13.png': '8b8178bdf0325644f5d8f83b809650398bb2725809efdb0f5ed87743cc6b34d4',
    '2020-01-02-14.png': '4f55c5105044a7d0a0fe1c95fcf3e51cda4829097c17e0c0cd0eb2eeee489601',
}


class Mask(CloudFile):
    """Use the archive reader for bounded, version-checked ranges only."""

    def __init__(self, directory, key, download):
        self.etag, self.size = OBJECTS[key]
        self.root = directory / key
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        stamp = datetime.strptime(key, '%Y%m%d%H%M')
        self.url = ('https://noaa-himawari8.s3.amazonaws.com/AHI-L2-FLDK-Clouds/'
                    + stamp.strftime('%Y/%m/%d/%H%M/Himawari8_AHI_FLDK_%Y%j_%H%M_00_CLOUD_MASK_EN.nc'))
        self.blocks, self.offset = {}, 0
        pages, expected = PAGES[key]
        data = sha256()
        for page in pages.split():
            start = int(page)*BLOCK
            if download:
                self.online = True
                block = super()._block(start)
            else:
                with (self.root / f'{start}.bin').open('rb') as source:
                    block = source.read(BLOCK+1)
                if len(block) != min(BLOCK, self.size-start):
                    raise ValueError('云掩膜分块不完整')
                self.blocks[start] = block
            data.update(block)
        if data.hexdigest() != expected:
            raise ValueError('云掩膜版本校验失败')

    def _block(self, start):
        if start not in self.blocks:
            raise ValueError('超出已核验的云产品窗口')
        return self.blocks[start]


def _tile(directory, day, row, sat, download):
    from PIL import Image
    name = f'{day}-{row}.png'
    path = directory / name
    if not path.exists() and download:
        url = (f'https://gibs.earthdata.nasa.gov/wmts/epsg4326/best/MODIS_{sat}_Cloud_Fraction_Night'
               f'/default/{day}/2km/5/{row}/36.png')
        with urlopen(url, timeout=30) as stream:
            raw = stream.read(1_000_000)
        if sha256(raw).hexdigest() != TILES[name]:
            raise ValueError('极轨云量版本已变')
        _store(path, raw)
    with path.open('rb') as source:
        if sha256(source.read(1_000_000)).hexdigest() != TILES[name]:
            raise ValueError('极轨云量摘要校验失败')
    with Image.open(path) as image:
        return image.convert('RGBA')


def layer(directory, prior, day, slot, sat, download=False):
    import h5py
    key = day.replace('-', '') + slot
    with Mask(directory, key, download) as obj, h5py.File(obj, 'r') as file:
        values = {k: file[k][4410:4700, 2979:3230] for k in (
            'Latitude', 'Longitude', 'CloudMask', 'CloudMaskQualFlag', 'CloudProbability')}
    tiles = {r: _tile(directory, day, r, sat, download) for r in (13, 14)}
    palette = {tuple(map(int, item.get('rgb').split(','))): int(item.get('sourceValue'))
               for item in parse(_local(prior, 'cloud_f.xml', False)).iter('ColorMapEntry')
               if item.get('transparent') == 'false'}

    def pixel(x, y, lat, lon):
        def v(k):
            return float(values[k][y-4411, x-2980])
        if abs(lat-v('Latitude')) > .0001 or abs(lon-v('Longitude')) > .0001:
            raise ValueError('云掩膜坐标与葵花不符')
        row, sy = divmod(int((90-lat)*512/9), 512)
        col, sx = divmod(int((180+lon)*512/9), 512)
        if col != 36 or row not in tiles:
            raise ValueError('超出云量栅格范围')
        rgba = tiles[row].getpixel((sx, sy))
        return dict(mask=int(v('CloudMask')), flag=int(v('CloudMaskQualFlag')),
                    cloud_probability=round(v('CloudProbability'), 5),
                    fraction=palette.get(rgba[:3]) if rgba[3] == 255 else None)
    return pixel
