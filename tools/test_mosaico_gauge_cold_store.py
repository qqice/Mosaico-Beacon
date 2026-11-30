"""Exercise the retained NAND decoder and the exact GCT1 source binding."""
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]


class LegacyColdStoreTests(unittest.TestCase):
    def test_malformed_missing_interrupted_and_paired_records(self):
        code=r'''
#include "mosaico_gauge_cold_store_model.h"
#include <openssl/sha.h>
#include <cassert>
using namespace mosaico_legacy_cold;
bool hash(const uint8_t* p,size_t n,Digest& out){return SHA256(p,n,out.data())!=nullptr;}
constexpr Mac mac{0x24,1,2,3,4,5};
void page(nand::Page& out,unsigned seq,unsigned phase,
          const mosaico_gauge_contrast::Record& g) {
    out={};
    const auto put=[&](size_t at,uint64_t value,size_t n){nand::put(out,at,value,n);};
    put(0,0x31444347,4);put(4,1,2);put(6,80,2);put(8,seq,8);out[16]=phase;
    out[24]=1;put(72,336,2);
    put(80,0x31454342,4);put(84,1,2);put(86,48,2);put(88,288,2);put(90,256,2);
    put(128,0x314d4347,4);put(132,1,2);put(134,288,2);put(136,1,2);
    out[138]=phase;put(140,seq,4);
    auto* b=out.data()+144;
    std::memcpy(b,mac.data(),mac.size());
    put(150,0x0220,2);put(152,3,2);b[10]=4;b[11]=1;
    put(156,0x70a767be,4);put(160,0x91336fc0,4);
    put(164,g.generation,4);put(168,g.epoch,8);b[32]=1;
    constexpr char domain[]="MOSAICO-GAUGE-COLD-SOURCE-v1\n";
    std::array<uint8_t,sizeof(domain)-1+23+222> source{};
    std::memcpy(source.data(),domain,sizeof(domain)-1);
    auto* p=source.data()+sizeof(domain)-1;
    std::memcpy(p,b,11);std::memcpy(p+11,b+20,12);
    std::memcpy(p+23,g.source.data(),g.source.size());
    assert(SHA256(source.data(),source.size(),b+144));
    std::array<uint8_t,188> binding{};
    bytes::put(binding.data(),0x31424347,4);bytes::put(binding.data()+4,1,2);
    bytes::put(binding.data()+6,binding.size(),2);
    std::memcpy(binding.data()+8,b,180);
    assert(SHA256(binding.data(),binding.size(),out.data()+40));
    put(2044,nand::crc(out,2044),4);
}
int main() {
    Pages pages;
    for(auto& p:pages)p.fill(255);
    Record c;
    assert(load(pages,mac,c,hash)==Status::Missing);
    mosaico_gauge_contrast::Record g;
    g.generation=12;g.epoch=42;g.source=mosaico_gauge_contrast::sourceFixture;
    page(pages[2],1,1,g);
    assert(load(pages,mac,c,hash)==Status::Blocked); // Orphan without marker.
    nand::marker(pages[0]);
    assert(load(pages,mac,c,hash)==Status::Paired && c.phase==1 && matchesSource(c,g,hash));
    auto different=g;different.source[0]^=1;
    assert(!matchesSource(c,different,hash));
    auto mismatched=g;++mismatched.epoch;
    assert(!matchesSource(c,mismatched,hash));
    auto otherMac=mac;++otherMac[5];
    assert(load(pages,otherMac,c,hash)==Status::Blocked);
    page(pages[3],2,6,g);
    assert(load(pages,mac,c,hash)==Status::Paired && c.phase==6);
    page(pages[3],3,6,g);
    assert(load(pages,mac,c,hash)==Status::Blocked); // Missing intermediate record.
    page(pages[3],2,6,g);
    pages[3][190]^=1;
    assert(load(pages,mac,c,hash)==Status::Blocked);
}
'''
        with tempfile.TemporaryDirectory() as folder:
            src=Path(folder)/'codec.cpp'
            exe=Path(folder)/'codec'
            src.write_text(code)
            flags=subprocess.check_output(['pkg-config','--cflags','--libs','openssl'],text=True).split()
            subprocess.run(['c++','-std=c++17','-I'+str(ROOT/'main/hal/mosaico'),str(src),*flags,'-o',str(exe)],check=True)
            subprocess.run([str(exe)],check=True)


if __name__=='__main__':
    unittest.main()
