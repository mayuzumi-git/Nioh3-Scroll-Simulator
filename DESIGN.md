---
version: alpha
name: 仁王3 绘卷模拟器
description: 供中文玩家按槽位对照绘卷与本轮候选的本地工具
colors:
  primary: "#d9b066"
  background: "#111317"
  panel: "#191d24"
  text: "#e6eaf0"
  muted: "#98a2b3"
typography:
  sans:
    fontFamily: "Microsoft YaHei, PingFang SC, Segoe UI, sans-serif"
  mono:
    fontFamily: "ui-monospace, Consolas, monospace"
rounded:
  DEFAULT: "10px"
  sm: "6px"
spacing:
  gap: "8px"
components:
  button: {}
  card: {}
  dialog: {}
---

# 仁王3 绘卷模拟器

## Overview
面向简体中文玩家的只读工具。玩家需要一边看游戏，一边按槽位核对本轮变化。

## Colors
以 web/index.html 的 :root 变量为准。深色面板承载数据，金色用于主操作、星号和焦点，蓝色标固定，紫色标恩宠。提示同时给出文字。词条名称在对照、扫描和方案中按游戏品级使用白、黄、蓝、紫、绿、橙色，恩宠名用绿色。模拟器数值降档另用文字列出。

## Typography
正文用系统中文字体，种子与数值用等宽字体。沿用页面的 .mono 和 .slot-val。

## Layout
保留游戏内槽序。宽屏左侧当前词条、右侧本轮候选，窄屏按槽位上下排列。槽 1 默认只读，PS 校准中可按实机修正名称、颜色和数值，始终不可洗。

## Elevation & Depth
卡片以边框分隔，弹窗复用 .modal-dialog 和 .modal-head，遮罩隔离后台操作。

## Shapes
沿用卡片圆角、紧凑按钮和 .slot-num 序号。

## Components
表单复用 input、button、.row-actions 和 .notice。普通选择使用原生下拉框。反推的名称输入共用可搜索列表，重开时显示全表，支持方向键、回车和 Esc。反推使用原生 dialog，支持 Esc 关闭和焦点返回。修改输入后清除旧结果，明确提示不唯一和未知信息。

## Do's and Don'ts
同一槽位的数值与分位分开标注。不要把推测的分位、剩余战斗次数或添画保底当成读档数据。

界面只常显标题、短标签、数据和操作状态。必要说明收进问号，支持悬停、点击和键盘聚焦，按 Esc 收起。
