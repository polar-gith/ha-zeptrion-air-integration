"""Build the zeptrionAIR logo and icon from the original house-and-bulb artwork in docs/brand/previous/:
the signature is replaced by "zeptrionAIR" and "for Feller" in DejaVu Sans. Writes logo/icon PNGs to the current directory."""
from PIL import Image, ImageDraw, ImageFont
RED=(222,41,0,255)
def build(src, out):
    im=Image.open(src).convert('RGBA'); px=im.load(); w,h=im.size
    red=lambda p: p[3]>40
    # find right wall x-range at a row above the script
    ys=[y for y in range(h) if any(red(px[x,y]) for x in range(w-60,w))]
    # wall columns: scan row 340*h/550
    yw=int(h*0.62)
    wall=[x for x in range(w//2,w) if red(px[x,yw])]
    wx0,wx1=min(wall)-3,max(wall)+3
    # script top: first row below bulb with red pixels left of x=200
    ytop=next(y for y in range(int(h*0.6),h) if any(red(px[x,y]) for x in range(0,int(w*0.35))))
    # wall bottom: last row where wall present continuously before script interferes -> estimate as ytop+14*scale
    s=w/512
    wall_end=int(ytop+14*s)
    for y in range(ytop-2,h):
        for x in range(w):
            if wx0<=x<=wx1 and y<=wall_end: continue
            px[x,y]=(0,0,0,0)
    d=ImageDraw.Draw(im)
    band_top=wall_end+int(12*s); band_bot=h-int(4*s)
    bh=band_bot-band_top
    B='/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf'; R='/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'
    def fit(font,text,maxw,maxh):
        size=int(200*s)
        while True:
            f=ImageFont.truetype(font,size); b=d.textbbox((0,0),text,font=f)
            if b[2]-b[0]<=maxw and b[3]-b[1]<=maxh: return f,b
            size-=1
    f1,b1=fit(B,'zeptrionAIR',w*0.86,bh*0.52)
    f2,b2=fit(R,'for Feller',w*0.50,bh*0.30)
    gap=int(bh*0.10)
    tot=(b1[3]-b1[1])+gap+(b2[3]-b2[1])
    y=band_top+(bh-tot)//2
    d.text(((w-(b1[2]-b1[0]))//2-b1[0],y-b1[1]),'zeptrionAIR',font=f1,fill=RED)
    y+=b1[3]-b1[1]+gap
    d.text(((w-(b2[2]-b2[0]))//2-b2[0],y-b2[1]),'for Feller',font=f2,fill=RED)
    im.save(out)
    return im
P='docs/brand/previous/'  # run from the repository root
for n in ['logo','icon']:
    big=build(P+n+'@2x.png', n+'@2x.png')
    big.resize((big.width//2,big.height//2),Image.LANCZOS).save(n+'.png')
# preview sheet
sheet=Image.new('RGBA',(1100,600),(255,255,255,255))
sheet.paste(Image.open('logo@2x.png'),(20,20),Image.open('logo@2x.png'))
dk=Image.new('RGBA',(540,600),(30,30,30,255)); i=Image.open('icon@2x.png'); dk.paste(i,(14,44),i)
sheet.paste(dk,(560,0))
sheet.convert('RGB').save('preview.png')
