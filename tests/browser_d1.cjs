/* 用本地独立数据库和模拟连接验证现有管理站点。 */
const {chromium}=require('playwright');
const assert=require('node:assert/strict');

async function main(){
  const origin=process.env.D1_BROWSER_APP||'http://127.0.0.1:8810';
  if(!['localhost','127.0.0.1'].includes(new URL(origin).hostname)) throw new Error('仅允许本地测试站点');
  const password=process.env.D1_BROWSER_PASSWORD;
  assert(password,'请提供测试数据库的管理员口令');
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||'/usr/bin/chromium',args:['--no-sandbox']});
  const errors=[];
  try{
    for(const width of [1440,390,320]){
      const page=await browser.newPage({viewport:{width,height:920}});
      page.on('pageerror',e=>errors.push(e.message));
      await page.goto(origin+'/admin');
      await page.getByLabel('管理员标识').fill('AdminAA');
      await page.getByLabel('密码或登录密钥').fill(password);
      await page.getByRole('button',{name:'登录',exact:true}).click();
      await page.getByRole('heading',{name:'赛事创建向导'}).waitFor();
      await page.getByLabel('赛事名称').fill('D1 界面验收 '+width);
      await page.getByRole('button',{name:'保存填写进度'}).click();
      await page.reload();
      await page.getByLabel('赛事名称').waitFor();
      assert.equal(await page.getByLabel('赛事名称').inputValue(),'D1 界面验收 '+width);
      await page.getByRole('button',{name:'下一步',exact:true}).click();
      await page.getByLabel('每局回合上限（可选）').fill('4');
      await page.getByRole('button',{name:'下一步',exact:true}).click();
      await page.getByLabel('搜索模型').fill('模拟');
      assert.equal(await page.locator('.d1-models .d1-model').count(),4);
      for(const box of await page.locator('.d1-models input[type=checkbox]').all())await box.check();
      assert.equal(await page.getByText('已选 4 个模型',{exact:true}).count(),1);
      assert.equal(await page.locator('textarea:visible').count(),0);
      if(process.env.D1_SCREENSHOTS&&(width===390||width===1440))
        await page.screenshot({path:process.env.D1_SCREENSHOTS+'/D1-赛事向导-'+width+'.png',fullPage:true});
      await page.getByRole('button',{name:'下一步',exact:true}).click();
      await page.getByLabel('赛事赛制').selectOption('swiss');
      await page.getByLabel('几胜晋级').fill('2');
      await page.getByLabel('几败淘汰').fill('4');
      await page.getByRole('button',{name:'下一步',exact:true}).click();
      await page.getByLabel('开发预设').selectOption('快速测试');
      assert.equal(await page.getByLabel('开发时长（分钟）').inputValue(),'5');
      await page.getByLabel('截止前请求隔离编译').uncheck();
      assert(await page.getByLabel('截止前运行接口冒烟测试').isDisabled());
      assert.equal(await page.getByText('直连外网',{exact:true}).count(),1);
      assert.equal(await page.getByRole('checkbox',{name:'直连外网'}).count(),0);
      for(const selector of ['.d1-area','.d1-steps','.d1-fields']){
        const overflow=await page.locator(selector).first().evaluate(n=>n.scrollWidth>n.clientWidth+2);
        assert(!overflow,width+' px 布局溢出 '+selector);
      }
      await page.getByRole('button',{name:'下一步',exact:true}).click();
      await page.getByRole('button',{name:'运行开赛预检',exact:true}).click();
      await page.getByText('服务端规则及名单校验通过。',{exact:true}).waitFor();
      await page.getByRole('button',{name:'下一步',exact:true}).click();
      await page.getByRole('button',{name:'预览并保存草稿'}).click();
      await page.getByRole('alertdialog',{name:'保存赛事草稿'}).getByRole('button',{name:'确认提交'}).click();
      await page.getByRole('button',{name:'预览开始开发'}).click();
      await page.getByRole('alertdialog',{name:'确认开始开发'}).getByRole('button',{name:'确认提交'}).click();
      await page.getByRole('button',{name:'打开开发与直播'}).waitFor();
      await page.getByRole('button',{name:'规则',exact:true}).click();
      await page.getByRole('heading',{name:'规则工作台'}).waitFor();
      await page.getByLabel('正式联赛席位',{exact:true}).fill('12');
      await page.getByLabel('Major 参赛人数',{exact:true}).fill('8');
      await page.locator('.d1-area').getByLabel('Major 直邀名额',{exact:true}).fill('4');
      await page.locator('.d1-area').getByLabel('Major 资格赛晋级名额',{exact:true}).fill('4');
      assert.equal(await page.getByText('正式名次积分 · 12 个排名',{exact:true}).count(),1);
      await page.getByRole('button',{name:'保存草稿',exact:true}).click();
      await page.getByRole('alertdialog').getByRole('button',{name:'确认提交'}).click();
      await page.getByRole('button',{name:'提交审批',exact:true}).click();
      await page.getByRole('alertdialog').getByRole('button',{name:'确认提交'}).click();
      await page.getByRole('button',{name:'审批通过',exact:true}).click();
      await page.getByRole('alertdialog').getByRole('button',{name:'确认提交'}).click();
      await page.getByRole('button',{name:'启用规则',exact:true}).click();
      await page.getByRole('alertdialog').getByRole('button',{name:'确认提交'}).click();
      await page.getByText(/当前生效版本 v\d+ · 已启用/).waitFor();
      if(process.env.D1_SCREENSHOTS&&width===1440)
        await page.screenshot({path:process.env.D1_SCREENSHOTS+'/D1-规则工作台.png',fullPage:true});
      const overflow=await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+2);
      assert(!overflow,width+' px 规则工作台溢出');
      console.log(width+' px 赛事向导、预览、开发确认、规则审批和启用通过');
      await page.close();
    }
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
