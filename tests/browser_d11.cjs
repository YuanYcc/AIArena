/* 本地 Chromium 验收。所有模型均使用隔离数据库中的占位连接。 */
const {chromium}=require('playwright');
const assert=require('node:assert/strict');

async function main(){
  const origin=process.env.D1_BROWSER_APP||'http://127.0.0.1:8810';
  assert(['localhost','127.0.0.1'].includes(new URL(origin).hostname),'用本机测试实例执行');
  assert(process.env.D1_BROWSER_PASSWORD,'缺少测试口令');
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM_PATH||'/usr/bin/chromium',args:['--no-sandbox']});
  const errors=[];
  try{
    for(const width of [1440,768,390,320]){
      const page=await browser.newPage({viewport:{width,height:900}});
      const seen=[];
      page.on('pageerror',e=>errors.push(e.message));
      page.on('request',req=>seen.push(new URL(req.url()).pathname));
      await page.goto(origin+'/admin');
      await page.getByLabel('管理员标识').fill('AdminAA');
      await page.getByLabel('密码或登录密钥').fill(process.env.D1_BROWSER_PASSWORD);
      await page.getByRole('button',{name:'登录',exact:true}).click();
      await page.getByRole('button',{name:'开发与直播',exact:true}).first().click();
      await page.getByRole('heading',{name:'当前开发场次'}).waitFor();
      const cards=page.getByTestId('development-card');
      await cards.last().waitFor();
      assert.equal(await cards.count(),2);
      assert.equal(await page.locator('.d11-live-model').count(),0);
      assert(!seen.some(url=>/^\/api\/admin\/live\/development\/[^/]+$/.test(url)),'折叠时不加载模型明细');
      assert.equal(await page.getByText('历史开发场次',{exact:true}).evaluate(e=>e.parentElement.open),false);
      if((width===390||width===1440)&&process.env.D1_SCREENSHOTS)
        await page.screenshot({path:process.env.D1_SCREENSHOTS+'/D1.1-赛事聚合-'+width+'.png'});
      await cards.filter({hasText:'排队验证 24 个模型'}).getByRole('button',{name:'排队验证 24 个模型'}).click();
      await page.getByRole('list',{name:'模型开发详情'}).waitFor();
      assert.equal(await page.locator('.d11-live-model').count(),24);
      await page.getByRole('button',{name:'工作区 回归模拟模型 01'}).click();
      await page.getByRole('button',{name:'bot.cpp',exact:true}).waitFor();
      if(width===390&&process.env.D1_SCREENSHOTS)
        await page.screenshot({path:process.env.D1_SCREENSHOTS+'/D1.1-模型列表-390.png'});
      const expanded=page.getByRole('button',{name:'排队验证 24 个模型'});
      assert.equal(await expanded.getAttribute('aria-expanded'),'true');
      if(width===1440){
        await page.waitForTimeout(5000);
        assert.equal(await expanded.getAttribute('aria-expanded'),'true');
        assert.equal(await page.locator('.d11-live-model').count(),24);
      }
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2),true);
      await expanded.click();
      await page.getByRole('button',{name:'排队验证 12 个模型'}).click();
      await page.getByRole('list',{name:'模型开发详情'}).waitFor();
      assert.equal(await page.locator('.d11-live-model').count(),12);
      await page.getByRole('button',{name:'排队验证 12 个模型'}).click();
      await page.getByText('历史开发场次',{exact:true}).click();
      const history=page.locator('details').filter({has:page.getByText('历史开发场次',{exact:true})});
      await history.getByRole('button',{name:'下一页'}).waitFor();
      await history.getByRole('button',{name:'下一页'}).click();
      await history.getByText(/2 \/ \d+ 页/).waitFor();
      await history.getByLabel('选择本页历史场次').check();
      await history.getByRole('button',{name:'批量归档',exact:true}).click();
      await page.getByRole('alertdialog',{name:'归档历史开发场次'}).getByRole('button',{name:'确认提交'}).click();
      await page.getByText('已归档开发场次',{exact:true}).click();
      const archived=page.locator('details').filter({has:page.getByText('已归档开发场次',{exact:true})});
      await archived.getByTestId('development-card').first().waitFor();
      await page.getByRole('button',{name:'赛历',exact:true}).click();
      const schedule=page.locator('.d1-section').filter({has:page.getByRole('heading',{name:'赛季赛事与草稿'})});
      const search=schedule.getByLabel('搜索赛事');
      const row=name=>schedule.locator('.d11-event-row').filter({hasText:name});
      const confirm=async title=>page.getByRole('alertdialog',{name:title}).getByRole('button',{name:'确认提交'}).click();
      await search.fill('删除草稿 '+width);
      await row('删除草稿 '+width).getByRole('button',{name:'删除',exact:true}).click();
      await confirm('删除赛事');
      await row('删除草稿 '+width).waitFor({state:'hidden'});
      await search.fill('取消待删 '+width);
      await row('取消待删 '+width).getByRole('button',{name:'取消赛事',exact:true}).click();
      await confirm('取消赛事');
      await row('取消待删 '+width).getByText(/已取消/).waitFor();
      await row('取消待删 '+width).getByRole('button',{name:'删除',exact:true}).click();
      await confirm('删除赛事');
      await row('取消待删 '+width).waitFor({state:'hidden'});
      await search.fill('保留归档 '+width);
      await row('保留归档 '+width).getByRole('button',{name:'归档',exact:true}).click();
      await confirm('归档赛事');
      await page.reload();
      await search.fill('保留归档 '+width);
      await schedule.getByText('没有符合筛选条件的赛事。',{exact:true}).waitFor();
      await schedule.getByLabel('赛事状态').selectOption('archived');
      await row('保留归档 '+width).waitFor();
      for(const name of ['删除草稿 ','取消待删 ']){
        await search.fill(name+width);
        await schedule.getByText('没有符合筛选条件的赛事。',{exact:true}).waitFor();
      }
      assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+2),true);
      console.log(width+' px 聚合、模型工作区、历史分页归档、赛事删除和刷新持久性通过');
      await page.close();
    }
    assert.deepEqual(errors,[]);
  }finally{await browser.close();}
}
main().catch(e=>{console.error(e.message);process.exitCode=1;});
