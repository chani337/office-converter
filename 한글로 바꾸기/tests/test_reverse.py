import json
from pathlib import Path
import shutil
import sys
import tempfile
import types
import unittest
from unittest.mock import MagicMock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import pymupdf
from docx import Document
import prepare
import reverse
import converter

class ReverseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # 한국어 전용 문서 기준 검사. 한영 혼합 기본값(kor+eng)은 OcrQualityTests에서 검사.
        cls.env=patch.dict('os.environ',{'PDF_OCR_LANGUAGE':'kor'});cls.env.start()
        cls.temp=tempfile.TemporaryDirectory()
        cls.root=Path(cls.temp.name)
        cls.native=cls.root/'일반.pdf';cls.scan=cls.root/'스캔.pdf'
        with pymupdf.open() as doc:
            p=doc.new_page()
            p.insert_text((50,60),'한글 문서 변환 테스트',fontname='korea',fontsize=18)
            p.insert_text((50,100),'한국어 문장을 수정할 수 있습니다.',fontname='korea',fontsize=12)
            for y in (150,190,230):p.draw_line((50,y),(350,y))
            for x in (50,200,350):p.draw_line((x,150),(x,230))
            for x,y,t in [(65,175,'항목'),(215,175,'금액'),(65,215,'교재'),(215,215,'10000')]:p.insert_text((x,y),t,fontname='korea',fontsize=12)
            doc.save(cls.native)
            with pymupdf.open() as raster:
                q=raster.new_page();q.insert_image(q.rect,pixmap=p.get_pixmap(dpi=300));raster.save(cls.scan)
        cls.docx,cls.report=prepare.prepare(cls.native,cls.root/'native-out',log=lambda _:None)
        cls.ocr_docx,cls.ocr_report=prepare.prepare(cls.scan,cls.root/'ocr-out',log=lambda _:None)
    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup();cls.env.stop()

    def test_native_korean_and_table(self):
        self.assertFalse(self.report['pages'][0]['ocr'])
        self.assertIn('한국어 문장을 수정할 수 있습니다.',prepare.docx_text(self.docx))
        tables=Document(self.docx).tables
        self.assertEqual(len(tables),1)
        self.assertEqual(tables[0].cell(1,0).text,'교재')
        self.assertEqual(self.report['docx_text_retention'],1.0)

    def test_real_korean_ocr_and_grid(self):
        self.assertTrue(self.ocr_report['pages'][0]['ocr'])
        text=prepare.normalized(prepare.docx_text(self.ocr_docx))
        self.assertIn('한글문서변환테스트',text)
        self.assertIn('한국어문장을수정할수있습니다',text)
        self.assertIn('교재',text)
        self.assertIn('10000',text)
        self.assertTrue(Document(self.ocr_docx).tables)
        self.assertTrue(self.ocr_report['warnings'])

    def test_ocr_font_size_matches_original(self):
        # 글자 크기를 잉크 폭으로 추정해 원본보다 약 14% 작게 나왔다(11pt → 9.5pt).
        import re,zipfile
        xml=zipfile.ZipFile(self.ocr_docx).read('word/document.xml').decode('utf-8')
        sizes=[]
        for run in re.findall(r'<w:r>.*?</w:r>',xml,re.S):
            size=re.search(r'<w:sz w:val="(\d+)"',run)
            if '수정할' in re.sub(r'<[^>]+>','',run) and size:sizes.append(int(size.group(1))/2)
        self.assertTrue(sizes)
        self.assertLessEqual(abs(sizes[0]-12),1,sizes)  # 원본 본문 12pt

    def test_mixed_pdf(self):
        mixed=self.root/'mixed.pdf'
        with pymupdf.open() as d:
            for file in (self.native,self.scan):
                with pymupdf.open(file) as source:d.insert_pdf(source)
            d.save(mixed)
        docx,report=prepare.prepare(mixed,self.root/'mixed-out',log=lambda _:None)
        self.assertEqual([p['ocr'] for p in report['pages']],[False,True])
        self.assertEqual(prepare.normalized(prepare.docx_text(docx)).count('한글문서변환테스트'),2)

    def test_bad_and_encrypted(self):
        bad=self.root/'bad.pdf';bad.write_bytes(b'bad')
        with self.assertRaises(Exception):prepare.prepare(bad,self.root/'bad-out')
        encrypted=self.root/'locked.pdf'
        with pymupdf.open() as d:d.new_page();d.save(encrypted,encryption=pymupdf.PDF_ENCRYPT_AES_256,user_pw='pw',owner_pw='owner')
        with self.assertRaises(ValueError):prepare.prepare(encrypted,self.root/'locked-out')

    def test_model_integrity(self):
        folder=prepare.verify_models()
        self.assertTrue((folder/'kor.traineddata').exists())

    def fake_prepare(self,src,folder,mode,log):
        shutil.copy2(self.docx,folder/'편집용.docx')
        (folder/'추출문자.txt').write_text('한글')
        return folder/'편집용.docx',json.loads(json.dumps(self.report))

    def test_completion_skip_and_deleted_hwp_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);watch=root/'input';watch.mkdir();src=watch/'보고서.pdf';shutil.copy2(self.native,src)
            engine=MagicMock()
            def save(a,b):
                Path(b).write_bytes(bytes.fromhex('d0cf11e0a1b11ae1')+b'test only')
                return {'hancom_version':'MOCK','hwp_text_retention':1.0}
            engine.convert.side_effect=save
            with patch.object(reverse,'prepare',side_effect=self.fake_prepare):
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
                self.assertFalse(reverse.process(src,watch,root/'output',engine))
                manifest=root/'output'/src.name/'.complete.json'
                old=json.loads(manifest.read_text(encoding='utf-8'));old['version']=1
                manifest.write_text(json.dumps(old),encoding='utf-8')
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
                (root/'output'/(src.name+' (1)')/'보고서.hwp').unlink()
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
            self.assertTrue(src.exists())

    def test_flat_folder_and_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);watch=root/'input';watch.mkdir();src=watch/'보고서.pdf';shutil.copy2(self.native,src)
            engine=MagicMock();calls=[0]
            def save(a,b):
                calls[0]+=1
                Path(b).write_bytes(bytes.fromhex('d0cf11e0a1b11ae1')+b'v%d'%calls[0])
                return {'hancom_version':'MOCK','hwp_text_retention':1.0}
            engine.convert.side_effect=save
            flat=root/reverse.FLAT_FOLDER/'보고서.hwp'
            with patch.object(reverse,'prepare',side_effect=self.fake_prepare):
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
                self.assertTrue(flat.read_bytes().endswith(b'v1'))
                self.assertFalse(reverse.process(src,watch,root/'output',engine))
                with src.open('ab') as f:f.write(b'\n% changed')
                self.assertTrue(reverse.process(src,watch,root/'output',engine))
            self.assertEqual([p.name for p in flat.parent.iterdir()],['보고서.hwp'])
            self.assertTrue(flat.read_bytes().endswith(b'v2'))
            events=[json.loads(l) for l in (root/'.events.jsonl').read_text(encoding='utf-8').splitlines()]
            self.assertEqual([e['event'] for e in events],['start','done','skip','start','done'])
            self.assertEqual(events[1]['flat'],str(flat))

    def test_failed_hwp_keeps_docx_not_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);watch=root/'in';watch.mkdir();src=watch/'보고서.pdf';shutil.copy2(self.native,src)
            engine=MagicMock();engine.convert.side_effect=RuntimeError('HWP failure')
            with patch.object(reverse,'prepare',side_effect=self.fake_prepare):
                with self.assertRaises(RuntimeError):reverse.process(src,watch,root/'out',engine)
            self.assertTrue((root/'확인 필요'/src.name/'편집용.docx').exists())
            self.assertFalse(list((root/'out').rglob('.complete.json')))

    def test_hwp_2018_2022_common_com_contract_mock(self):
        for version in ('10.0 (2018 mock)','12.0 (2022 mock)'):
            with self.subTest(version=version),tempfile.TemporaryDirectory() as tmp:
                dst=Path(tmp)/'result.hwp';app=MagicMock();pc=MagicMock();reg=MagicMock()
                app.Version=version;app.Open.return_value=True;app.RegisterModule.return_value=True
                app.GetTextFile.return_value=prepare.docx_text(self.docx)
                def save(*a):dst.write_bytes(bytes.fromhex('d0cf11e0a1b11ae1')+b'mock');return True
                app.SaveAs.side_effect=save
                client=types.ModuleType('win32com.client');client.DispatchEx=MagicMock(return_value=app)
                package=types.ModuleType('win32com');package.client=client
                with patch.dict(sys.modules,{'win32com':package,'win32com.client':client,'pythoncom':pc,'winreg':reg}):
                    result=converter.save_hwp(self.docx,dst)
                self.assertEqual(result['hwp_text_retention'],1.0)
                app.SaveAs.assert_called_once_with(str(dst),'HWP','')
                self.assertEqual(app.Open.call_count,2)
                self.assertFalse(app.XHwpWindows.Item(0).Visible)
                app.Quit.assert_called_once()



class OcrQualityTests(unittest.TestCase):
    def test_fragment_words_dropped(self):
        words=[('한글',(53,46,82,62),18),('츠',(51,46,62,53),18),('{그',(69,46,84,53),18),('문서',(105,46,136,62),18)]
        self.assertEqual([w for w,_,_ in prepare.rows([prepare.drop_fragments(words)])[0]],['한글','문서'])

    def test_duplicate_reads_and_stacked_lines(self):
        # 같은 글자를 두 번 읽은 줄('매일')은 한 번만, 위아래로 쌓인 다른 줄은 섞지 않는다.
        main=[('[장소',(383,619,406,629),8),('매일',(445,619,464,629),8),('05:30',(471,619,497,629),8)]
        again=[('시]',(428,620,440,629),7),('매일',(446,620,464,629),7)]
        lower=[('동기화',(383,633,410,643),8),('기록',(415,633,433,643),8)]
        result=[[w for w,_,_ in row] for row in prepare.rows([again,lower,main])]
        self.assertEqual(result,[['[장소','시]','매일','05:30'],['동기화','기록']])

    def test_ink_band_picks_own_line(self):
        import numpy as np
        ink=np.zeros((100,50),dtype=bool);ink[20:30,5:45]=True;ink[34:36,5:45]=True;ink[60:70,5:45]=True
        # 상자가 아래 줄까지 부풀어도(15~75) 가장 진한 띠(20~36, 자모 틈 포함)만 고른다.
        top,bottom=prepare.ink_band(ink,(0,15,50,75),1,20)
        self.assertEqual((top,bottom),(20,36))

    def test_table_wall_splits_segment(self):
        words=[('항목',(66,166,88,176),12),('금액',(96,166,118,176),12)]
        self.assertEqual(len(prepare.segments(words)),1)
        self.assertEqual(len(prepare.segments(words,walls=[(92,150,190)])),2)

    def test_size_outlier_with_body_height_snaps_to_body(self):
        # OCR이 글자마다 띄어 읽은 줄은 글자 폭이 좁게 잡혀 6pt대로 작아졌다(높이는 본문과 같음).
        body=[('본문 글자 줄 %d'%i,(0,i*20,150,i*20+11),9.2) for i in range(5)]
        pieces=body+[('조 건( 출 발 지',(0,120,70,131.3),6.2),('1. 제목',(0,150,80,164.4),14.1)]
        sizes=[round(size,1) for _,_,size in prepare.fitted_sizes(pieces)]
        self.assertEqual(sizes[5],sizes[0])  # 높이가 본문과 같으면 본문 크기
        self.assertGreater(sizes[6],12)      # 높이도 큰 제목은 그대로

    def test_cell_text_never_overflows_room(self):
        # 본문 비율로 통일하다 칸 폭을 넘치면 pdf2docx가 넘친 글자('휴무의')를 버렸다.
        font=pymupdf.Font('korea')
        body=[('가나다라 마바',(0,i*20,200,i*20+11),9) for i in range(5)]
        long='공 개 좌 표 운 영 시 간 휴무의'
        pieces=body+[(long,(0,120,100,131),9)]
        room=font.text_length(long,fontsize=9)*0.95
        rooms=[0]*5+[room]
        _,_,size=prepare.fitted_sizes(pieces,rooms=rooms)[5]
        self.assertLessEqual(font.text_length(long,fontsize=size),room+0.01)

    def test_ocr_font_space_matches_hwp_and_falls_back(self):
        font=prepare.ocr_font()
        if font.name.startswith('Dotum'):
            self.assertEqual(font.glyph_advance(32),0.5)  # 한글이 그리는 돋움 공백 폭
        with tempfile.TemporaryDirectory() as temp,patch.dict('os.environ',{'WINDIR':temp}):
            prepare.ocr_font.cache_clear()
            try:
                self.assertEqual(prepare.ocr_font().name,pymupdf.Font('korea').name)
            finally:
                prepare.ocr_font.cache_clear()

    def test_broken_pdf_leaves_no_work_folder(self):
        # 깨진 PDF에서 MuPDF가 파일을 쥔 채 실패하면 Windows에서 '.작업-' 폴더가 남고
        # 'WinError 32'가 원래 오류를 가렸다.
        with tempfile.TemporaryDirectory() as temp:
            temp=Path(temp);watch=temp/'in';out=temp/'out';watch.mkdir();out.mkdir()
            src=watch/'깨짐.pdf';src.write_bytes(b'%PDF-1.4 broken')
            with self.assertRaises(ValueError):
                reverse.process(src,watch,out,engine=None)
            self.assertFalse(list(out.rglob('.작업-*')))

    def test_non_ascii_tessdata_path(self):
        # Tesseract는 '한글로 바꾸기' 같은 비ASCII 경로의 학습 데이터를 열지 못한다.
        folder=prepare.verify_models()
        str(folder).encode('ascii')
        self.assertTrue((folder/'kor.traineddata').is_file())

    def test_spacing_restored_from_gaps(self):
        def ch(c,x0,x1):return {'c':c,'bbox':(x0,0,x1,10)}
        raw={'blocks':[{'lines':[{'spans':[{'size':12,'chars':[
            ch('본',0,9),ch('문',16,23),ch('서',23,32),ch('는',32,41),ch('A',48,54),ch('I',54,57)]}]}]}]}
        self.assertEqual([w for w,_,_ in prepare.spaced_lines(raw)[0]],['본','문서는','AI'])

    def test_spacing_with_ink_tight_boxes(self):
        # 실제 스캔 측정값. 글자 상자가 잉크에 딱 맞으면 한글 폭(약 7pt)의 절반을 기준으로 삼아
        # 글자 사이 간격(약 4~5pt)까지 띄어쓰기로 보고 '원 문 을 날 짜 별 로'처럼 나눴다.
        glyphs=[('원',8.6,5.5),('문',6.2,5.5),('을',5.5,8.9),('날',7.6,4.1),('짜',7.0,4.8),('별',5.3,5.5),
                ('로',6.2,7.0),('계',10.5,0),('산',10.5,0),('할',10.5,6.8),('수',9.8,0)]
        chars,x=[],0
        for c,width,gap in glyphs:
            chars.append({'c':c,'bbox':(x,0,x+width,12)});x+=width+gap
        raw={'blocks':[{'lines':[{'spans':[{'size':12,'chars':chars}]}]}]}
        self.assertEqual([w for w,_,_ in prepare.spaced_lines(raw)[0]],['원문을','날짜별로','계산할','수'])

    def test_mixed_korean_english_scan(self):
        with tempfile.TemporaryDirectory() as temp, pymupdf.open() as doc:
            temp=Path(temp);p=doc.new_page()
            p.insert_text((50,80),'한국관광공사 TourAPI 장소 정보를 사용합니다.',fontname='korea',fontsize=12)
            p.insert_text((50,110),'테이블 app_user 컬럼 user_id 설명',fontname='korea',fontsize=12)
            with pymupdf.open() as raster:
                q=raster.new_page();q.insert_image(q.rect,pixmap=p.get_pixmap(dpi=200));raster.save(temp/'scan.pdf')
            with patch.dict('os.environ',{},clear=False) as env:
                env.pop('PDF_OCR_LANGUAGE',None)
                docx,report=prepare.prepare(temp/'scan.pdf',temp/'out',log=lambda _:None)
            self.assertEqual(report['ocr_language'],'kor+eng')
            text=prepare.docx_text(docx)
            self.assertIn('TourAPI',prepare.normalized(text))  # 한국어 전용(kor)이면 '100|' 등으로 깨짐
            self.assertIn('테이블 app_user',text)  # 띄어쓰기 유지, 탭으로 쪼개지지 않음

    def test_inserted_text_width_matches_plan(self):
        # 내장 'korea' 글꼴은 영문·숫자·공백까지 1em 고정폭으로 들어가 계획한 폭의 2배 가까이 되었다.
        # 표 칸을 넘친 글자는 pdf2docx가 버리고, 영문 열은 오른쪽 정렬로 잡혔다.
        with pymupdf.open() as doc, pymupdf.open() as raster, pymupdf.open() as target:
            p=doc.new_page()
            p.insert_text((50,80),'place_embedding 1024 app_user',fontname='helv',fontsize=12)
            q=raster.new_page();q.insert_image(q.rect,pixmap=p.get_pixmap(dpi=200))
            prepare.ocr_page(q,target,prepare.verify_models(),[])
            font=prepare.ocr_font();spans=[]
            for block in target[0].get_text('dict')['blocks']:
                for line in block.get('lines',[]):
                    spans+=[s for s in line['spans'] if s['text'].strip()]
            self.assertTrue(spans)
            for s in spans:
                planned=font.text_length(s['text'],fontsize=s['size'])
                self.assertAlmostEqual(s['bbox'][2]-s['bbox'][0],planned,delta=planned*0.05)


class DocxImportRegressionTests(unittest.TestCase):
    def test_requires_insert_option_to_avoid_hanword(self):
        app=MagicMock()
        app.Open.side_effect=lambda path,fmt,args: 'insert:true' in args
        method=converter.open_docx_in_hwp(app,Path('input.docx'))
        self.assertEqual(method,'OOXML 삽입')
        app.Open.assert_called_once_with('input.docx','OOXML','forceopen:true;insert:true')
        app.Clear.assert_called_once_with(1)

    def test_fallback_keeps_insert_and_clears_partial_document(self):
        app=MagicMock();app.Open.side_effect=[False,True]
        method=converter.open_docx_in_hwp(app,Path('input.docx'))
        self.assertEqual(method,'자동 인식 삽입')
        self.assertEqual(app.Clear.call_count,2)
        self.assertEqual(app.Open.call_args_list[1].args,('input.docx','','forceopen:true;insert:true'))

    def test_both_failed_raise_no_false_success(self):
        app=MagicMock();app.Open.return_value=False
        with self.assertRaisesRegex(RuntimeError,'Open 반환값 False'):
            converter.open_docx_in_hwp(app,Path('input.docx'))
        app.SaveAs.assert_not_called()

if __name__=='__main__':unittest.main()
